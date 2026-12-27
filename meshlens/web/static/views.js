"use strict";
// Topology, Tests (monitors, speed tests) and discovery views. Uses helpers from app.js.

const LINK_TYPE = { wan: "Internet line", ethernet: "Ethernet", powerline: "Powerline", wireless: "Wi-Fi backhaul",
  "wireless (preferred parent)": "Wi-Fi backhaul (from its settings)", "wireless (through this unit)": "Wi-Fi, through this unit", "ethernet or unknown": "Ethernet or unknown", unknown: "unknown", wifi: "Wi-Fi" };
const KIND_ICON = { internet: "🌐", router: "◎", node: "◉", powerline: "⚡", device: "•" };

function linkText(l) {
  if (!l || !l.type) return "";
  if (l.type === "wireless" && l.bands && l.bands.length) {
    return "Wi-Fi backhaul " + l.bands.map((b) => `${esc(b.band)} GHz <span class="${rssiClass(b.rssi)}">${esc(b.rssi ?? "?")} dBm</span>`
      + (b.parent && b.parent !== l.bands[0].parent ? ` <span class="muted">(to ${esc(unitName(b.parent))})</span>` : "")).join(" · ");
  }
  if (l.type === "wireless" || l.type === "wifi") {
    const parts = [LINK_TYPE[l.type], l.band ? `${l.band} GHz` : "", l.rssi != null ? `<span class="${rssiClass(l.rssi)}">${esc(l.rssi)} dBm</span>` : "",
      l.tx_rate ? `${esc(Math.round(l.tx_rate))} Mbit/s` : ""];
    return parts.filter(Boolean).join(" · ");
  }
  if (l.type === "powerline") {
    const cls = l.slowest == null ? "" : l.slowest < 20 ? "bad" : l.slowest < 50 ? "warn" : "good";
    return `Powerline <span class="${cls}">↓ ${esc(l.down_mbps ?? "?")} / ↑ ${esc(l.up_mbps ?? "?")} Mbit/s</span>`;
  }
  return esc(LINK_TYPE[l.type] || l.type) + (l.via ? ` via ${esc(l.via)}` : "");
}

/** The mesh units only: who connects through whom, and whether each uses the uplink it is fixed to. */
function renderMesh(t) {
  const byId = Object.fromEntries(t.nodes.map((n) => [n.id, n]));
  const isUnit = (n) => n.kind === "router" || n.kind === "node";
  // The nearest mesh unit above something, stepping over powerline adapters.
  const above = (n) => { let p = byId[n.parent]; while (p && !isUnit(p)) p = byId[p.parent]; return p ? p.id : null; };
  const kids = {}, clients = {};
  for (const n of t.nodes) {
    const up = above(n);
    if (n.kind === "node") (kids[up] ||= []).push(n);
    else if (n.kind === "device") (clients[up] ||= new Set()).add(n.label.toLowerCase());   // several connections, one device
  }
  const router = t.nodes.find((n) => n.kind === "router"), nodes = t.nodes.filter((n) => n.kind === "node");
  $("#mesh-card").hidden = !router || !nodes.length;
  if ($("#mesh-card").hidden) return;
  const fixedText = (n) => {
    const f = n.fixed;
    if (!f) return '<span class="muted">No fixed uplink</span>';
    const want = esc(unitName(f.parent));
    if (f.state === "elsewhere") return `<span class="bad">⚠ Fixed to ${want}, but using ${esc(unitName(above(n)))}</span>`;
    if (f.state === "unknown") return `<span class="muted">Fixed to ${want}, no live reading of the link</span>`;
    const other = f.other_bands.map((b) => `${esc(b.band)} GHz still on ${esc(unitName(b.parent))}`).join(", ");
    return `<span class="good">✓ Fixed to ${want}</span>${other ? ` <span class="warn">(${other})</span>` : ""}`;
  };
  const render = (n) => {
    const c = clients[n.id] ? clients[n.id].size : 0;
    return `<li><div class="tnode ${esc(n.kind)}"><span class="ticon">${KIND_ICON[n.kind]}</span>
        <div><b>${esc(n.label)}</b> <span class="pill">${c} device${c === 1 ? "" : "s"}</span>
          <div class="muted small">${esc((n.model || "").replace(/_/g, " "))}${n.reachable === 0 ? " · not readable now" : ""}</div>
          ${n.kind === "node" ? `<div class="tlink small">${linkText(n.link)}</div><div class="small">${fixedText(n)}</div>` : ""}</div></div>
        ${kids[n.id] ? `<ul>${kids[n.id].map(render).join("")}</ul>` : ""}</li>`;
  };
  $("#mesh-tree").innerHTML = `<ul class="tree">${render(router)}</ul>`;
  const fixed = nodes.filter((n) => n.fixed), away = fixed.filter((n) => n.fixed.state === "elsewhere").length;
  const ok = fixed.filter((n) => n.fixed.state === "ok").length;
  $("#mesh-meta").className = `small ${away ? "bad" : "muted"}`;
  $("#mesh-meta").textContent = !fixed.length ? `${nodes.length} units, none with a fixed uplink`
    : away ? `${away} of ${fixed.length} units not on their fixed uplink` : `${ok} of ${fixed.length} units confirmed on their fixed uplink`;
}

async function loadTopology() {
  await refreshBase();
  const [t, p] = await Promise.all([api("/api/topology"), api("/api/powerline")]);
  renderMesh(t);
  const showDev = $("#topo-devices").checked, onlyWeak = $("#topo-weak").checked;
  const kids = {};
  for (const n of t.nodes) (kids[n.parent || ""] ||= []).push(n);
  const infra = (n) => n.kind !== "device";
  const devOk = (n) => !onlyWeak || (n.health != null && n.health < 80) || (n.link.rssi != null && n.link.rssi < -70);
  const render = (n) => {
    const children = kids[n.id] || [];
    const sub = children.filter(infra);
    // One computer with several connections (e.g. built-in Ethernet + a dock) shares a name: show it once.
    const grouped = {};
    for (const c of children.filter((c) => !infra(c) && devOk(c))) {
      const key = /^([0-9a-f]{2}:){5}[0-9a-f]{2}$/i.test(c.label) ? c.mac : c.label.toLowerCase();
      if (grouped[key]) { grouped[key].count += 1; grouped[key].ips.push(c.ip); }
      else grouped[key] = { ...c, count: 1, ips: [c.ip] };
    }
    const devs = Object.values(grouped);
    const h = n.health && n.health.score != null ? ` <span class="pill ${scoreClass(n.health.score)}">${esc(n.health.score)}</span>` : "";
    const meta = [n.model, n.ip].filter(Boolean).map(esc).join(" · ");
    const devList = showDev && devs.length ? `<details class="topo-devs" ${devs.length <= 8 ? "open" : ""}><summary>${devs.length} device${devs.length > 1 ? "s" : ""}
        <span class="muted small">${devs.filter((d) => d.link.type === "wifi").length} Wi-Fi · ${devs.filter((d) => d.link.type !== "wifi").length} wired/other</span></summary>
        <div class="chips">${devs.sort((a, b) => (a.link.rssi ?? 0) - (b.link.rssi ?? 0)).map((d) => `<a href="#" class="chip" data-mac="${esc(d.mac)}" title="${esc([d.ips.filter(Boolean).join(", "), d.vendor, d.dtype, d.count > 1 ? `${d.count} network connections` : ""].filter(Boolean).join(" · "))}">
          ${d.watched ? "★ " : ""}${esc(d.label)}${d.count > 1 ? ` <span class="pill">${d.count} connections</span>` : ""} <span class="muted small">${linkText(d.link)}</span>${d.health != null && d.health < 60 ? ' <span class="bad">●</span>' : ""}</a>`).join("")}</div></details>` : "";
    return `<li><div class="tnode ${esc(n.kind)} ${n.reachable === 0 ? "down" : ""}"><span class="ticon">${KIND_ICON[n.kind] || "•"}</span>
        <div><b>${esc(n.label)}</b>${h}<div class="muted small">${meta}</div>${n.parent ? `<div class="tlink small">${linkText(n.link)}</div>` : ""}</div></div>
        ${devList}${sub.length ? `<ul>${sub.map(render).join("")}</ul>` : ""}</li>`;
  };
  const root = t.nodes.find((n) => n.kind === "internet");
  $("#topo-tree").innerHTML = root ? `<ul class="tree">${render(root)}</ul>` : '<p class="muted">No data yet: the map appears after the first router poll.</p>';
  $("#topo-meta").textContent = `${t.nodes.filter((n) => n.kind === "device").length} devices online · built ${fmtTime(t.generated)}`;

  if (p.adapters.length) {
    const name = Object.fromEntries(p.adapters.map((a) => [a.mac, a.name || a.product || a.mac]));
    $("#plc-body").className = "";
    $("#plc-body").innerHTML = `<table><tr><th>Adapter</th><th>Model</th><th>Address</th><th>Firmware</th><th>Devices behind it</th></tr>
      ${p.adapters.map((a) => `<tr><td>${esc(a.name)} ${a.attached_to_router ? '<span class="pill">wired to router</span>' : ""}</td><td>${esc(a.product)}</td>
        <td>${esc(a.ip)}</td><td class="muted small">${esc((a.firmware || "").split("_")[0])}</td><td>${a.attached_to_router ? '<span class="muted">whole network</span>' : esc(a.bridged.length)}</td></tr>`).join("")}</table>
      <h4>Links (PHY rate, real throughput is roughly half)</h4>
      <table><tr><th>Between</th><th>One way</th><th>Other way</th><th>Slowest</th></tr>
      ${p.links.map((l) => `<tr><td>${esc(l.a_name)} ↔ ${esc(l.b_name)}</td><td>${esc(l.a_to_b)} Mbit/s</td><td>${esc(l.b_to_a)} Mbit/s</td>
        <td class="${l.slowest < 20 ? "bad" : l.slowest < 50 ? "warn" : "good"}">${esc(l.slowest)} Mbit/s</td></tr>`).join("")}</table>
      <p class="muted small">Read ${esc(ago(p.status.last_poll))} from ${esc(p.status.asked || "?")}${p.status.error ? ` · <span class="bad">${esc(p.status.error)}</span>` : ""}</p>`;
  } else {
    $("#plc-body").innerHTML = `No powerline adapters read yet. ${p.status.error ? esc(p.status.error) : ""} Add an adapter address under Settings → Powerline if they aren't found.`;
  }
}

// ---------------------------------------------------------------- tests
let monTimer = null;
async function loadTests() {
  await refreshBase();
  const live = await api("/api/monitor/live");
  $("#mon-live").innerHTML = "<tr><th>Target</th><th>What</th><th>Last</th><th>Average</th><th>Worst (p95)</th><th>Jitter</th><th>Loss</th><th>Last 5 min</th></tr>" +
    (live.map((t, i) => { const loss = t.sent ? (100 * t.lost) / t.sent : 0;
      return `<tr><td>${esc(t.label)}</td><td class="muted small">${esc(t.kind.replace("_", " "))}</td><td>${t.last_ms != null ? esc(t.last_ms) + " ms" : '<span class="bad">lost</span>'}</td>
      <td>${t.avg_ms != null ? esc(t.avg_ms) + " ms" : ""}</td><td class="${t.p95_ms > 100 ? "bad" : t.p95_ms > 40 ? "warn" : ""}">${t.p95_ms != null ? esc(t.p95_ms) + " ms" : ""}</td>
      <td class="${t.jitter_ms > 30 ? "bad" : t.jitter_ms > 10 ? "warn" : ""}">${t.jitter_ms != null ? esc(t.jitter_ms) + " ms" : ""}</td>
      <td class="${loss >= 2 ? "bad" : loss > 0 ? "warn" : ""}">${loss.toFixed(1)}%</td><td><canvas class="mini" data-i="${i}"></canvas></td></tr>`; }).join("")
      || '<tr><td colspan="8" class="muted">Monitor starting…</td></tr>');
  document.querySelectorAll("canvas.mini").forEach((c) => drawMini(c, live[c.dataset.i].series));
  const sel = $("#mon-target"), cur = sel.value;
  sel.innerHTML = live.map((t) => `<option value="${esc(t.target)}">${esc(t.label)}</option>`).join("");
  if (cur && live.some((t) => t.target === cur)) sel.value = cur;
  await loadMonitorHistory();
  await loadSpeed();
  clearInterval(monTimer);
  monTimer = setInterval(() => { if (!$("#tests").hidden && $("#drawer").hidden) loadTestsLive(); else clearInterval(monTimer); }, 10000);
}
async function loadTestsLive() {
  const live = await api("/api/monitor/live");
  document.querySelectorAll("canvas.mini").forEach((c) => live[c.dataset.i] && drawMini(c, live[c.dataset.i].series));
}

function drawMini(canvas, series) {
  const ctx = canvas.getContext("2d"), w = (canvas.width = 240), h = (canvas.height = 48), css = getComputedStyle(document.body);
  ctx.clearRect(0, 0, w, h);
  const vals = series.map((s) => s[1]).filter((v) => v != null), max = Math.max(5, ...vals);
  series.forEach(([, v], i) => { const x = (i / Math.max(1, series.length - 1)) * (w - 2) + 1;
    if (v == null) { ctx.fillStyle = css.getPropertyValue("--bad"); ctx.fillRect(x - 1, 0, 2, h); return; }
    const bh = Math.max(2, (v / max) * (h - 4)); ctx.fillStyle = css.getPropertyValue("--accent"); ctx.fillRect(x - 1, h - bh, 2, bh); });
}

async function loadMonitorHistory() {
  const target = $("#mon-target").value; if (!target) return;
  const hist = await api(`/api/monitor/history?hours=${$("#mon-hours").value}&target=${encodeURIComponent(target)}`);
  const rows = (hist[0] || {}).rows || [];
  const c = $("#mon-chart"), ctx = c.getContext("2d"), w = (c.width = c.clientWidth * 2), h = (c.height = 360), css = getComputedStyle(document.body), col = (v) => css.getPropertyValue(v).trim();
  ctx.clearRect(0, 0, w, h); ctx.font = "22px system-ui";
  if (rows.length < 2) { ctx.fillStyle = col("--muted"); ctx.fillText("Collecting: history appears after a couple of minutes.", 20, h / 2); return; }
  const pad = 50, t0 = rows[0][0], t1 = rows[rows.length - 1][0], max = Math.max(5, ...rows.map((r) => Math.min(r[2] ?? 0, 1000)));
  const x = (t) => pad + ((t - t0) / Math.max(60, t1 - t0)) * (w - 2 * pad), y = (v) => h - pad - (Math.min(v, max) / max) * (h - 2 * pad);
  ctx.strokeStyle = col("--line"); ctx.fillStyle = col("--muted");
  for (const f of [0, 0.5, 1]) { ctx.beginPath(); ctx.moveTo(pad, y(max * f)); ctx.lineTo(w - pad, y(max * f)); ctx.stroke(); ctx.fillText(`${Math.round(max * f)} ms`, 0, y(max * f) - 4); }
  for (let i = 0; i < 5; i++) { const t = t0 + ((t1 - t0) * i) / 4; ctx.fillText(new Date(t * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }), x(t) - 28, h - 12); }
  rows.forEach((r) => { if (r[4] > 0) { ctx.fillStyle = col("--bad"); ctx.globalAlpha = Math.min(1, 0.25 + r[4] / r[5]); ctx.fillRect(x(r[0]) - 2, pad, 4, h - 2 * pad); ctx.globalAlpha = 1; } });
  for (const [idx, c2, lw] of [[2, "--warn", 1.5], [1, "--accent", 3]]) {
    ctx.strokeStyle = col(c2); ctx.lineWidth = lw; ctx.beginPath(); let on = false;
    rows.forEach((r) => { if (r[idx] == null) { on = false; return; } on ? ctx.lineTo(x(r[0]), y(r[idx])) : ctx.moveTo(x(r[0]), y(r[idx])); on = true; }); ctx.stroke(); }
}

async function loadSpeed() {
  const [tests, st] = await Promise.all([api("/api/speedtests?days=30"), api("/api/status")]);
  const where = (t) => t.location === "router" ? "router" : "pc";
  const label = { router: "On the router (the internet line)", pc: "From this PC (line + its path)" };
  const card = (w) => { const t = tests.filter((x) => where(x) === w && !x.error).slice(-1)[0];
    if (!t) return `<div class="card"><h4>${label[w]}</h4><p class="muted">${w === "router" ? (st.speedtest.router_enabled ? "No router test yet."
      : "Router tests are off. Turn them on under Settings → Monitors and speed tests (this accepts Ookla's terms). Results of tests you run in the ASUS app appear here anyway.")
      : "No test from this PC yet."}</p></div>`;
    return `<div class="card"><h4>${label[w]}</h4><div class="speed-cards">
      <div><div class="big">${esc(t.down_mbps ?? "–")}</div><div class="muted small">Mbit/s down</div></div>
      <div><div class="big">${esc(t.up_mbps ?? "–")}</div><div class="muted small">Mbit/s up</div></div>
      <div><div class="big">${esc(t.idle_ms ?? "–")}</div><div class="muted small">ms idle</div></div>
      <div><div class="big">${esc(t.down_loaded_ms ?? "–")} / ${esc(t.up_loaded_ms ?? "–")}</div><div class="muted small">ms loaded (down / up)</div></div>
      <div><div class="big grade g-${esc((t.grade || "").replace("+", "p"))}">${esc(t.grade || "–")}</div><div class="muted small">bufferbloat</div></div></div>
      <p class="muted small">${esc(fmtTime(t.ts))} · ${esc(t.trigger)} · ${esc(t.server)}</p></div>`; };
  $("#speed-last").innerHTML = card("router") + card("pc");
  $("#speed-run-router").disabled = !st.speedtest.router_enabled || st.speedtest.router_running;
  $("#speed-run-router").title = st.speedtest.router_enabled ? "" : "Turn on in Settings → Monitors and speed tests";
  const ok = tests.filter((t) => !t.error && t.down_mbps != null);
  const ser = {};
  for (const t of ok) { const w = where(t) === "router" ? "router" : "PC";
    (ser[`Download (${w})`] ||= []).push([t.ts, t.down_mbps]); (ser[`Upload (${w})`] ||= []).push([t.ts, t.up_mbps]); }
  Charts.time($("#speed-chart"), { series: ser, type: "line", unit: "Mbit/s", empty: "The chart appears after the first speed tests." });
  $("#speed-table").innerHTML = "<thead><tr><th>When</th><th>Where</th><th>Down</th><th>Up</th><th>Idle</th><th>Loaded (down / up)</th><th>Bufferbloat</th><th>Server / note</th></tr></thead><tbody>" +
    tests.slice(-40).reverse().map((t) => `<tr><td class="muted small">${esc(fmtTime(t.ts))}</td><td><span class="pill">${where(t) === "router" ? "router" : "this PC"}</span></td>
      <td>${esc(t.down_mbps ?? "")}</td><td>${esc(t.up_mbps ?? "")}</td><td>${esc(t.idle_ms ?? "")}</td><td>${esc(t.down_loaded_ms ?? "–")} / ${esc(t.up_loaded_ms ?? "–")}</td>
      <td class="grade g-${esc((t.grade || "").replace("+", "p"))}">${esc(t.grade || "")}</td>
      <td class="small ${t.error ? "bad" : "muted"} wrap">${esc(t.error || `${t.trigger} · ${t.server || ""}`)}</td></tr>`).join("") + "</tbody>";
}

// ---------------------------------------------------------------- what is normal for a device, and "What happened at…"
const USE_LABEL = { mobile: "Carried around (phone, tablet, laptop)", fixed: "Stays put (TV, PC, speaker, console)",
  gadget: "Smart gadget (plug, bulb, sensor)", unknown: "Not sure" };

function hoursText(arr, min = 0.5) {
  const on = (arr || []).map((v, h) => [v, h]).filter(([v]) => v >= min).map(([, h]) => h);
  if (!on.length) return "rarely online";
  if (on.length === 24) return "all day";
  const runs = []; let start = on[0], prev = on[0];
  for (const h of on.slice(1).concat([99])) { if (h !== prev + 1) { runs.push(start === prev ? `${start}h` : `${start}–${prev + 1}h`); start = h; } prev = h; }
  return runs.join(", ");
}

function deviceNormal(d) {
  const n = d.normal, kind = USE_LABEL[d.kind] || d.kind;
  const share = (o) => Object.entries(o || {}).slice(0, 3).map(([k, v]) => `${esc(k.includes(":") ? unitName(k) : bandLabel(k))} ${Math.round(v * 100)}%`).join(", ");
  const normal = !n ? '<p class="muted small">MeshLens hasn\'t learned this device yet: it needs a day of history, and a week before it uses it.</p>'
    : `<div class="kv">
      <div>Learned from</div><div>${esc(n.days)} day${n.days === 1 ? "" : "s"}${n.ready ? "" : ' <span class="muted small">(used once it has 7)</span>'}</div>
      <div>Disconnects</div><div>usually about ${esc(Math.round(n.disc_median))} a day, 9 days in 10 under ${esc(Math.round(n.disc_p90))}</div>
      <div>Rough patches</div><div>usually about ${esc(Math.round(n.patch_median))} a day${(n.patch_hours || []).some((x) => x) ? ` · most around ${esc(hoursText(n.patch_hours.map((x) => x / Math.max(...n.patch_hours)), 0.5))}` : ""}</div>
      <div>Usual units</div><div>${share(n.units) || "–"}</div>
      <div>Usual bands</div><div>${share(n.bands) || "–"}</div>
      <div>Usual signal</div><div class="${rssiClass(n.rssi_median)}">${n.rssi_median != null ? esc(Math.round(n.rssi_median)) + " dBm" : "–"}</div>
      <div>Usually online</div><div>${esc(hoursText(n.hours))}</div></div>`;
  const pts = d.patches || [];
  const patches = pts.length ? `<ul class="small">${pts.slice(-8).reverse().map((p) => `<li>${esc(fmtTime(p.from))} · ${esc(p.joins)} joins in ${esc(Math.round(p.to - p.from))} s · ${p.units.map((u) => esc(unitName(u))).join(" → ")}
      <a href="#" data-story-at="${esc((p.from + p.to) / 2)}">What happened? →</a></li>`).join("")}</ul>` : '<p class="muted small">No rough patches in the last 24 h.</p>';
  const now = new Date(Date.now() - new Date().getTimezoneOffset() * 60000).toISOString().slice(0, 16);
  return `<h3>Normal for this device <button class="help" data-help="device-normal">?</button></h3>
    <p class="small">${esc(kind)}${d.user_kind ? "" : ' <span class="muted">(guessed; change it under Your notes)</span>'}${(d.addresses || []).length > 1 ? ` · also uses ${d.addresses.filter((m) => m !== d.mac).map((m) => `<span class="mono">${esc(m)}</span>`).join(", ")} (Wi-Fi 7 multi-link)` : ""}</p>
    ${normal}
    <h3>Rough patches today <button class="help" data-help="issue-rough_patches">?</button></h3>${patches}
    <h3>What happened at… <button class="help" data-help="device-story">?</button></h3>
    <form id="story-form" class="inline-form"><input type="datetime-local" id="story-at" value="${now}"> <button type="submit">Explain</button></form>
    <div id="story-out"></div>`;
}

async function showStory(mac, at) {
  const out = $("#story-out"); out.innerHTML = '<p class="muted">Reading what happened…</p>';
  try {
    const s = await api(`/api/devices/${encodeURIComponent(mac)}/story?at=${Math.round(at)}&span=1800`);
    const tone = { ok: "good", warn: "warn", bad: "bad", info: "muted" };
    out.innerHTML = `<p><b>${esc(s.headline)}</b></p>` + (s.steps.length ? `<ol class="story small">${s.steps.map((x) =>
      `<li><span class="muted">${esc(x.time)}</span> <span class="${tone[x.tone] || ""}">${esc(x.text)}</span></li>`).join("")}</ol>` : "")
      + ((s.units_health || []).some((u) => u.struggling) ? `<p class="small">Units struggling then: ${s.units_health.filter((u) => u.struggling)
        .map((u) => `${esc(u.name)} (up to ${esc(u.worst_lost)} of 30 pings lost${u.worst_p95 ? `, slowest ${esc(Math.round(u.worst_p95))} ms` : ""})`).join("; ")}</p>` : "");
  } catch (e) { out.innerHTML = `<p class="bad">${esc(e.message)}</p>`; }
}

function wireStory(d) {
  const f = $("#story-form"); if (!f) return;
  f.onsubmit = (e) => { e.preventDefault(); const v = $("#story-at").value; if (v) showStory(d.mac, new Date(v).getTime() / 1000); };
  document.querySelectorAll("[data-story-at]").forEach((a) => (a.onclick = (e) => {
    e.preventDefault(); const at = +a.dataset.storyAt;
    $("#story-at").value = new Date(at * 1000 - new Date().getTimezoneOffset() * 60000).toISOString().slice(0, 16);
    showStory(d.mac, at); $("#story-out").scrollIntoView({ behavior: "smooth", block: "nearest" });
  }));
}

// ---------------------------------------------------------------- device drawer extras (ports, services, names)
function deviceExtras(d) {
  const names = Object.entries(d.names || {}).map(([k, v]) => `${esc(v)} <span class="muted small">${esc(k)}</span>`).join(", ");
  const ports = d.ports || [];
  return `<h3>Discovery <button class="help" data-help="discovery">?</button></h3>
    <div class="kv"><div>Type</div><div>${esc(d.user_type || d.dtype || "unknown")}${d.model ? " · " + esc(d.model) : ""}</div>
      <div>Names seen</div><div>${names || '<span class="muted">none yet</span>'}</div>
      <div>Services</div><div>${(d.services || []).map((s) => `<span class="pill">${esc(s)}</span>`).join(" ") || '<span class="muted">none advertised</span>'}</div>
      <div>Last answered</div><div>${esc(ago(d.last_alive))}</div>
      <div>Ports scanned</div><div>${esc(ago(d.ports_scanned))} <button class="secondary small-btn" id="dev-scan" data-scan="${esc(d.mac)}">Scan ports now</button></div></div>
    ${ports.length ? `<table><tr><th>Port</th><th>Service</th><th>Details</th></tr>${ports.map((p) => `<tr><td>${esc(p.port)}/${esc(p.proto)}</td><td>${esc(p.service || "")}</td>
      <td class="wrap small">${p.title ? esc(p.title) + " " : ""}${p.banner ? `<span class="muted">${esc(p.banner)}</span>` : ""}
      ${[80, 81, 443, 8080, 8443, 8000, 8123, 5000, 5001, 9443, 8888, 3000, 9000].includes(p.port) && d.ip ? ` <a href="${esc((p.port === 443 || p.port === 8443 || p.port === 5001 || p.port === 9443 ? "https" : "http") + "://" + d.ip + ":" + p.port + "/")}" target="_blank" rel="noopener noreferrer">open ↗</a>` : ""}
      ${p.risk ? `<div class="warn">${esc(p.risk)}</div>` : ""}</td></tr>`).join("")}</table>` : '<p class="muted small">No open ports found (or not scanned yet).</p>'}
    ${(d.inventory || []).length ? `<h4>Changes</h4><ul class="small">${d.inventory.slice(0, 10).map((e) => `<li>${esc(fmtTime(e.ts))} · ${esc(e.kind.replace(/_/g, " "))} ${e.detail.port ? esc(e.detail.port) : ""} ${esc(e.detail.service || "")}${esc(e.detail.ip || "")}${e.detail.from ? ` (was ${esc(e.detail.from)})` : ""}</li>`).join("")}</ul>` : ""}`;
}

// ---------------------------------------------------------------- registration
LOADERS.topology = () => loadTopology();
LOADERS.tests = () => loadTests();
document.addEventListener("DOMContentLoaded", () => {
  ["#topo-devices", "#topo-weak"].forEach((s) => $(s).addEventListener("change", loadTopology));
  $("#mon-hours").addEventListener("change", loadMonitorHistory);
  $("#mon-target").addEventListener("change", loadMonitorHistory);
  const runSpeed = (where, btn, msg) => async () => {
    btn.disabled = true; $("#speed-msg").textContent = msg;
    try { const r = await post("/api/speedtest", { where }); $("#speed-msg").textContent = r.error ? r.error : `Done: ${r.down_mbps} / ${r.up_mbps} Mbit/s, bufferbloat ${r.grade || "?"}`; }
    catch (e) { $("#speed-msg").textContent = e.message; }
    btn.disabled = false; loadSpeed();
  };
  $("#speed-run").onclick = runSpeed("pc", $("#speed-run"), "Testing from this PC (about 30 s): idle latency, download, upload…");
  $("#speed-run-router").onclick = runSpeed("router", $("#speed-run-router"), "Testing on the router (about 40 s)…");
  for (const [id, what, msg] of [["#scan-sweep", "sweep", "Finding devices (about 10 s)…"], ["#scan-services", "services", "Listening for names and services (about 20 s)…"],
    ["#scan-ports", "ports", "Scanning ports on every device seen today (a few minutes)…"]])
    $(id).onclick = async () => { await post("/api/discovery/run", { what }); $("#scan-msg").textContent = msg + " Refresh to see results."; };
  document.addEventListener("click", async (e) => {
    const b = e.target.closest("[data-scan]");
    if (b) { b.disabled = true; b.textContent = "Scanning… reopen in a minute"; await post("/api/discovery/run", { what: "ports", mac: b.dataset.scan }); }
  });
});
