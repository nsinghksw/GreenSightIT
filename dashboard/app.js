/* Copyright (c) 2026 Nishant Singh
   SPDX-License-Identifier: MIT */
// Show any start-up error on the page instead of hanging at "CONNECTING" (usually an old cached file: press Ctrl+F5)
window.addEventListener("error", (e) => {
  const b = document.getElementById("sourceBadge"), st = document.getElementById("status");
  if (b) { b.className = "badge err"; b.textContent = "PAGE ERROR"; }
  if (st) st.textContent = "Page error: " + (e.message || e) + " - press Ctrl+F5 to reload the latest files";
});
"use strict";
/* GreenSight IT dashboard. Vanilla JS, no external libraries, works offline.
   All data comes from the GreenSight server API using the READ token. */

// ------------------------------------------------------------------ token & fetch
const $ = (id) => document.getElementById(id);
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
let TOKEN = "";
try {
  const m = location.hash.match(/token=([^&]+)/);
  if (m) { TOKEN = decodeURIComponent(m[1]); sessionStorage.setItem("gs_read", TOKEN); history.replaceState(null, "", location.pathname); }
  else TOKEN = sessionStorage.getItem("gs_read") || "";
} catch (e) { /* storage may be unavailable */ }

async function api(path) {
  const r = await fetch(path, { headers: { Authorization: "Bearer " + TOKEN }, cache: "no-store" });
  if (r.status === 401) { showToken(); throw new Error("unauthorized"); }
  if (!r.ok) throw new Error("HTTP " + r.status);
  return r.json();
}
// query string for the current window and region filter
const qs = (extra = "") => `?window=${winSel.value}${regSel.value ? "&region=" + encodeURIComponent(regSel.value) : ""}${extra}`;
async function download(path, fallbackName) {
  try {
    const r = await fetch(path, { headers: { Authorization: "Bearer " + TOKEN }, cache: "no-store" });
    if (!r.ok) throw new Error("HTTP " + r.status);
    const name = ((r.headers.get("Content-Disposition") || "").match(/filename="([^"]+)"/) || [])[1] || fallbackName;
    const blob = await r.blob(), a = document.createElement("a");
    a.href = URL.createObjectURL(blob); a.download = name; a.click(); setTimeout(() => URL.revokeObjectURL(a.href), 2000);
    $("status").textContent = "Downloaded " + name;
  } catch (e) { $("status").textContent = "Download failed: " + e.message; }
}
function showToken() { $("tokenPanel").hidden = false; const b = $("sourceBadge"); if (b && b.textContent === "CONNECTING") { b.className = "badge err"; b.textContent = "TOKEN NEEDED"; } }
$("tokenSave").addEventListener("click", () => {
  TOKEN = $("tokenInput").value.trim();
  try { sessionStorage.setItem("gs_read", TOKEN); } catch (e) {}
  $("tokenPanel").hidden = true; poll(true);
});

// ------------------------------------------------------------------ formatting
const fmt = {
  n: (v, d = 0) => (v === null || v === undefined || Number.isNaN(v)) ? "-" : Number(v).toLocaleString(undefined, { maximumFractionDigits: d, minimumFractionDigits: d }),
  pct: (v) => (v === null || v === undefined) ? "-" : Number(v).toFixed(1) + "%",
  usd: (v) => (v < 0 ? "-$" : "$") + Math.abs(Math.round(v)).toLocaleString(),
  k: (v) => (v < 0 ? "-$" : "$") + (Math.abs(v) >= 1e6 ? (Math.abs(v) / 1e6).toFixed(2) + "M" : (Math.abs(v) / 1000).toFixed(1) + "k"),
  bytes: (b) => { if (!b) return "0 B"; const u = ["B", "KB", "MB", "GB", "TB", "PB"]; const i = Math.min(5, Math.floor(Math.log(b) / Math.log(1024))); return (b / 1024 ** i).toFixed(i > 2 ? 1 : 0) + " " + u[i].replace("B", i ? "iB" : "B"); },
  dur: (s) => { s = Math.round(s || 0); if (s < 60) return s + " s"; if (s < 3600) return Math.round(s / 60) + " min"; return (s / 3600).toFixed(1) + " h"; },
  hour: (h) => { const hh = Math.floor(h), mm = Math.floor((h - hh) * 60); return String(hh).padStart(2, "0") + ":" + String(mm).padStart(2, "0"); },
  time: (t) => new Date(t * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }),
};
const STATE_COLORS = { busy: "#B5473A", active: "#2E7D5B", idle: "#8DBF5A", sleep: "#4F7A9A", off: "#3D4F4A", unknown: "#C4CEC9" };
const LEVER_META = {
  power: ["Endpoint power management", "Desktops that never sleep while unattended"],
  consolidate: ["Server consolidation", "Lightly used or comatose servers"],
  extend: ["Useful-life extension", "Ageing devices that still pass workload and health tests"],
  rightsize: ["Right-size next purchase", "High-spec endpoints with light workloads"],
  storage: ["Storage review", "Stale data for owner review (never auto-deleted)"],
  replace: ["Replace at refresh", "Ageing devices that fail tests (life extension not advised)"],
};

// ------------------------------------------------------------------ navigation: sections -> pages, filtered by view (role)
// The view changes the layout only. What each key may do is enforced by the server (read key: view only;
// admin key: settings, snapshots, statuses, agent changes).
const ROLE_PAGES = {
  leader: ["summary", "guide", "progress", "regions", "options", "actions", "business", "exceptions"],
  viewer: ["guide", "overview", "progress", "options", "actions", "business"],
  engineer: ["guide", "overview", "fleet", "exceptions", "agents", "methods"],
  admin: null,   // everything
};
const ROLE_HOME = { leader: "summary", engineer: "exceptions", admin: "guide", viewer: "guide" };
// opened on this computer -> Admin; opened through a shared link (any other address) -> Viewer, unless chosen before
const LOCAL = ["127.0.0.1", "localhost", "[::1]"].includes(location.hostname);
let ROLE = LOCAL ? "admin" : "viewer";
try { ROLE = localStorage.getItem("gs_role") || ROLE; } catch (e) { /* storage unavailable */ }
if (!(ROLE in ROLE_PAGES)) ROLE = "admin";
const LAST_TAB = {};
const allowed = (tab) => !ROLE_PAGES[ROLE] || ROLE_PAGES[ROLE].includes(tab);
function showTab(tab) {
  const b = document.querySelector(`.tab[data-tab="${tab}"]`);
  if (!b) return;
  const sec = b.dataset.sec;
  LAST_TAB[sec] = tab;
  document.querySelectorAll(".sec").forEach((x) => x.classList.toggle("active", x.dataset.sec === sec));
  document.querySelectorAll(".tab").forEach((x) => {
    x.classList.toggle("hide", x.dataset.sec !== sec || !allowed(x.dataset.tab));
    x.classList.toggle("active", x === b);
  });
  document.querySelectorAll(".panel").forEach((p) => p.classList.toggle("active", p.id === "tab-" + tab));
  render();
  if (tab === "agents") loadAgents();
  if (tab === "progress" || tab === "summary" || tab === "baseline") loadProgress();
}
function applyRole() {
  $("role").value = ROLE;
  document.querySelectorAll(".sec").forEach((s) => {
    const any = [...document.querySelectorAll(`.tab[data-sec="${s.dataset.sec}"]`)].some((t) => allowed(t.dataset.tab));
    s.classList.toggle("hide", !any);
  });
  document.body.dataset.role = ROLE;
}
document.querySelectorAll(".tab").forEach((b) => b.addEventListener("click", () => showTab(b.dataset.tab)));
document.querySelectorAll(".sec").forEach((s) => s.addEventListener("click", () => {
  const tabs = [...document.querySelectorAll(`.tab[data-sec="${s.dataset.sec}"]`)].map((t) => t.dataset.tab).filter(allowed);
  showTab(LAST_TAB[s.dataset.sec] && allowed(LAST_TAB[s.dataset.sec]) ? LAST_TAB[s.dataset.sec] : tabs[0]);
}));
$("role").addEventListener("change", () => {
  ROLE = $("role").value;
  try { localStorage.setItem("gs_role", ROLE); } catch (e) {}
  applyRole(); showTab(ROLE_HOME[ROLE]);
});
document.addEventListener("click", (e) => { const m = document.querySelector(".dlmenu[open]"); if (m && !m.contains(e.target)) m.open = false; });

// ------------------------------------------------------------------ tiny canvas charts
function setupCanvas(cv) {
  if (!cv.dataset.h) cv.dataset.h = cv.getAttribute("height") || "200";
  const dpr = window.devicePixelRatio || 1, w = cv.clientWidth || 600, h = Number(cv.dataset.h);
  cv.width = w * dpr; cv.height = h * dpr; cv.style.height = h + "px";
  const ctx = cv.getContext("2d"); ctx.setTransform(dpr, 0, 0, dpr, 0, 0); ctx.clearRect(0, 0, w, h);
  ctx.font = "11px Segoe UI, Calibri, sans-serif"; return { ctx, w, h };
}
function lineChart(cv, pts, series, opts = {}) {
  const { ctx, w, h } = setupCanvas(cv); const L = 40, R = opts.right ? 46 : 10, T = 10, B = 24;
  if (!pts.length) { ctx.fillStyle = "#7A8C85"; ctx.fillText("Waiting for data...", L, h / 2); return; }
  const t0 = pts[0].t, t1 = pts[pts.length - 1].t || t0 + 1;
  const x = (t) => L + (w - L - R) * ((t - t0) / Math.max(1, t1 - t0));
  const leftMax = opts.leftMax || 100;
  const rightMax = opts.right ? Math.max(1, ...pts.map((p) => p[opts.right] || 0)) * 1.15 : 1;
  ctx.strokeStyle = "#E3EAE6"; ctx.fillStyle = "#7A8C85"; ctx.lineWidth = 1;
  for (let i = 0; i <= 4; i++) {
    const y = T + (h - T - B) * i / 4; ctx.beginPath(); ctx.moveTo(L, y); ctx.lineTo(w - R, y); ctx.stroke();
    ctx.fillText(Math.round(leftMax * (1 - i / 4)) + (opts.unit || ""), 4, y + 4);
    if (opts.right) ctx.fillText(Math.round(rightMax * (1 - i / 4)) + " W", w - R + 4, y + 4);
  }
  [0, 0.5, 1].forEach((f) => { const t = t0 + (t1 - t0) * f; ctx.fillText(fmt.time(t), Math.min(w - R - 34, Math.max(L, x(t) - 16)), h - 6); });
  series.forEach((s) => {
    const max = s.key === opts.right ? rightMax : leftMax;
    ctx.strokeStyle = s.color; ctx.lineWidth = 2; ctx.beginPath(); let started = false;
    pts.forEach((p) => { const v = p[s.key]; if (v === null || v === undefined) { started = false; return; }
      const y = T + (h - T - B) * (1 - Math.min(v, max) / max); if (!started) { ctx.moveTo(x(p.t), y); started = true; } else ctx.lineTo(x(p.t), y); });
    ctx.stroke();
    if (s.fill) { ctx.lineTo(x(pts[pts.length - 1].t), h - B); ctx.lineTo(x(pts[0].t), h - B); ctx.closePath(); ctx.globalAlpha = 0.12; ctx.fillStyle = s.color; ctx.fill(); ctx.globalAlpha = 1; }
  });
}
function barChart(cv, labels, values) {
  const { ctx, w, h } = setupCanvas(cv); const L = 10, R = 10, T = 18, B = 24;
  const max = Math.max(...values.map(Math.abs), 1), min = Math.min(0, ...values), top = Math.max(0, ...values);
  const span = top - min || 1; const y = (v) => T + (h - T - B) * (top - v) / span;
  const bw = (w - L - R) / values.length;
  ctx.strokeStyle = "#B9C7C0"; ctx.beginPath(); ctx.moveTo(L, y(0)); ctx.lineTo(w - R, y(0)); ctx.stroke();
  values.forEach((v, i) => {
    const x = L + i * bw + bw * 0.18, bh = y(0) - y(v);
    ctx.fillStyle = v < 0 ? "#B5473A" : "#2E7D5B"; ctx.fillRect(x, Math.min(y(v), y(0)), bw * 0.64, Math.abs(bh));
    ctx.textAlign = "center";
    if (v < 0) { ctx.fillStyle = "#fff"; ctx.fillText((v / 1000).toFixed(0) + "k", x + bw * 0.32, y(0) + 14); }
    else { ctx.fillStyle = "#1E2B27"; ctx.fillText((v / 1000).toFixed(0) + "k", x + bw * 0.32, y(v) - 4); }
    ctx.fillStyle = "#7A8C85"; ctx.fillText(labels[i], x + bw * 0.32, h - 6); ctx.textAlign = "left";
  });
  void max;
}

// ------------------------------------------------------------------ state, preferences and refresh timer
let FLEET = null, HIST = null, FILES = [], EVENTS = [], DEV_SELECTED = null, SORT = { k: null, dir: 1 }, CAND_DEVICE = null;
const winSel = $("window"), regSel = $("region"), everySel = $("every");
try {
  const p = JSON.parse(localStorage.getItem("gs_prefs") || "{}");
  if (p.window) winSel.value = p.window; if (p.every !== undefined) everySel.value = p.every; if (p.region) { regSel.innerHTML += `<option>${esc(p.region)}</option>`; regSel.value = p.region; }
} catch (e) { /* storage unavailable */ }
if (!winSel.value) winSel.value = "3600";
if (!everySel.value) everySel.value = "5";
const savePrefs = () => { try { localStorage.setItem("gs_prefs", JSON.stringify({ window: winSel.value, every: everySel.value, region: regSel.value })); } catch (e) {} };
[winSel, regSel].forEach((el) => el.addEventListener("change", () => { savePrefs(); poll(true); }));
everySel.addEventListener("change", () => { savePrefs(); schedule(); });
$("refresh").addEventListener("click", () => poll(true));
$("dlXlsx").addEventListener("click", () => download("/api/report.xlsx" + qs(), "greensight-report.xlsx"));
$("dlCsv").addEventListener("change", (e) => { const t = e.target.value; if (t) download("/api/report.csv" + qs("&table=" + t), `greensight-${t}.csv`); e.target.value = ""; });

let TIMER = null, BUSY = false, FIRST_DONE = false;
function schedule() {
  clearTimeout(TIMER);
  const sec = Number(everySel.value);
  if (sec > 0) TIMER = setTimeout(() => poll(false), sec * 1000);
}
async function poll(force) {
  if (!TOKEN) { showToken(); $("status").textContent = "Read token needed"; return; }
  if (BUSY && !force) { schedule(); return; }   // never stack requests when refreshing every 2 s
  BUSY = true;
  try {
    const showAll = $("evAll") && $("evAll").checked;
    const [fleet, hist, files, ev] = await Promise.all([api("/api/fleet" + qs()), api("/api/history" + qs()), api("/api/files"),
      api("/api/events" + qs(showAll ? "&state=all" : ""))]);
    FLEET = fleet; HIST = hist; FILES = files; EVENTS = ev.events || [];
    await loadStatuses();
    if (!SNAPS || document.querySelector("#tab-progress.active, #tab-summary.active")) await loadProgress();
    fillRegions(fleet.all_regions || []);
    const every = Number(everySel.value), cache = fleet.cache_s || 0;
    $("status").textContent = "Connected · updated " + new Date().toLocaleTimeString() + (every && cache > every ? ` · server recomputes every ${cache}s for this window` : "");
    render();
    if (DEV_SELECTED) openDevice(DEV_SELECTED, true);
    if (FIND_KEY && !$("fDrawer").contains(document.activeElement)) openFinding(FIND_KEY, $("fDrawer").classList.contains("full"));
    if (!FIRST_DONE) { FIRST_DONE = true; const m = location.hash.match(/^#finding=(.+)$/); if (m) openFinding(decodeURIComponent(m[1]), true); }
    if (document.getElementById("tab-agents").classList.contains("active") && !(document.activeElement && document.activeElement.closest("#tab-agents form, #agPending"))) loadAgents();
  } catch (e) {
    $("status").textContent = "Connection problem: " + e.message;
    $("sourceBadge").className = "badge err"; $("sourceBadge").textContent = "DISCONNECTED";
  } finally { BUSY = false; schedule(); }
}
function fillRegions(list) {
  const cur = regSel.value, want = ["", ...list];
  if (cur && !want.includes(cur)) want.push(cur);
  const have = [...regSel.options].map((o) => o.value);
  if (have.join("|") !== want.join("|")) {
    regSel.innerHTML = want.map((r) => `<option value="${esc(r)}">${r ? esc(r) : "All regions"}</option>`).join("");
    regSel.value = cur;
  }
}
const GRID_COLORS = { Clean: "#2E7D5B", Mixed: "#C9861F", "Coal/gas-heavy": "#B5473A" };
const MIX_COLORS = { Coal: "#3D3D3D", Gas: "#B07A3B", "Oil/other fossil": "#8C6D62", Nuclear: "#7B5EA7", Hydro: "#2F78B5", Wind: "#5FB3C9", Solar: "#F2C230", "Bio/geo/other": "#7FAF5B" };
const glabel = (l) => l ? `<span class="glabel ${esc(l).replace("/", "-")}">${esc(l)}</span>` : "";
const mixbar = (m) => `<div class="mixbar" title="${esc(Object.entries(m || {}).map(([k, v]) => k + " " + v + "%").join(" · "))}">${Object.entries(m || {}).filter(([, v]) => v > 0).map(([k, v]) => `<div style="width:${v}%;background:${MIX_COLORS[k]}"></div>`).join("")}</div>`;
const sev = (v) => `<span class="sev ${esc(v)}">${esc(v)}</span>`;

// ------------------------------------------------------------------ render all
function render() {
  if (!FLEET) return;
  renderHeader(); renderGuide(); renderOverview(); renderExceptions(); renderEvents(); renderRegions(); renderExternal();
  renderBaseline(); renderFleet(); renderPatterns(); renderLevers(); renderActions(); renderBusiness(); renderData();
  renderSummary(); renderProgress(); renderOptions();
  $("genTime").textContent = "server data " + new Date(FLEET.generated * 1000).toLocaleTimeString();
}
function renderHeader() {
  const src = FLEET.totals.sources, b = $("sourceBadge");
  if (!src.length) { b.className = "badge"; b.textContent = "NO DATA YET"; }
  else if (src.length > 1) { b.className = "badge mixed"; b.textContent = "MIXED: REAL + SIMULATED"; }
  else if (src[0] === "simulated") { b.className = "badge sim"; b.textContent = "SERVER-FED SIMULATED DATA"; }
  else { b.className = "badge real"; b.textContent = "REAL AGENT DATA"; }
  const sc = $("simClock");
  if (FLEET.totals.sim_hour !== null && FLEET.totals.sim_hour !== undefined) { sc.hidden = false; sc.textContent = "Simulated local time " + fmt.hour(FLEET.totals.sim_hour) + (FLEET.totals.sim_hour < 7 || FLEET.totals.sim_hour >= 19 ? "  (night)" : "  (working day)"); }
  else sc.hidden = true;
}
function kpi(label, value, sub, cls = "") { return `<div class="kpi ${cls}"><div class="l">${esc(label)}</div><div class="v">${value}</div><div class="s">${esc(sub)}</div></div>`; }

function renderOverview() {
  const t = FLEET.totals, bt = t.by_type, L = FLEET.levers;
  $("kpis").innerHTML = [
    kpi("Systems observed", t.systems, `${t.fresh} reporting · ${t.stale} stale`),
    kpi("Servers · desktops · laptops · edge", `${bt.server || 0}·${bt.desktop || 0}·${bt.laptop || 0}·${bt.edge || 0}`, `${t.evidence_ok} with enough evidence`),
    kpi("CPU · power now", `${fmt.pct(t.cpu_mean_now)} · ${fmt.n(t.watts_now / 1000, 1)} kW`, "fleet mean CPU · modelled draw of fresh devices"),
    kpi("Annual energy (est.)", fmt.n(t.annual_kwh_est / 1000, 1) + " MWh", `${fmt.n(t.annual_tco2_est, 1)} t CO₂e/yr · each device's own grid`),
    kpi("Expenses / yr", fmt.k(t.annual_cost_usd), "electricity + cloud/colo bills"),
    kpi("Regions · sites · external", `${t.regions}·${t.sites}·${t.external}`, "external = cloud VMs + colocation servers"),
    kpi("Savings found", fmt.k(Object.entries(L).filter(([k]) => k !== "replace").reduce((a, [, v]) => a + v.usd_yr, 0)) + "/yr", "monitored devices only", "good"),
    kpi("Critical findings", (FLEET.exception_counts || {}).critical || 0, `${(FLEET.exception_counts || {}).high || 0} high · ${(FLEET.exception_counts || {}).warn || 0} warning`,
      (FLEET.exception_counts || {}).critical ? "bad" : (FLEET.exception_counts || {}).high ? "warn" : "good"),
  ].join("");
  if (document.querySelector("#tab-overview.active")) {
    const pts = HIST.points;
    lineChart($("cpuChart"), pts, [{ key: "cpu", color: "#2E7D5B", fill: true }, { key: "mem", color: "#4F7A9A" }, { key: "gpu", color: "#D9932B" }], { unit: "%" });
    const maxW = Math.max(1, ...pts.map((p) => p.watts || 0)) * 1.15;
    lineChart($("wattChart"), pts, [{ key: "watts", color: "#B5473A", fill: true }], { leftMax: Math.ceil(maxW / 500) * 500, unit: "" });
  }
  const st = t.states_now, total = Object.values(st).reduce((a, b) => a + b, 0) || 1;
  $("stateBar").innerHTML = Object.entries(st).filter(([, v]) => v).map(([k, v]) => `<div class="s-${k}" style="width:${100 * v / total}%" title="${k}: ${v}">${v}</div>`).join("");
  $("stateLegend").innerHTML = Object.entries(st).map(([k, v]) => `<span><span class="sw" style="background:${STATE_COLORS[k]}"></span>${k}: ${v}</span>`).join("");
  const top = (FLEET.exceptions || []).filter((e) => e.severity !== "info");
  $("alertCount").textContent = top.length;
  $("alerts").innerHTML = top.length ? top.slice(0, 40).map((e) => `<li class="${e.severity}">${sev(e.severity)} <b>${esc(e.device)}</b><span class="muted small">${esc(e.site || "")}</span><br>${esc(e.text)}</li>`).join("")
    : "<li>No critical findings. Every service host is reporting and unpressured.</li>";
  if (document.querySelector("#tab-overview.active")) regionBars($("regionChart"), FLEET.regions || []);
  $("leverSnap").innerHTML = ["power", "consolidate", "extend", "rightsize", "storage"].map((k) => {
    const v = L[k], m = LEVER_META[k];
    const val = k === "storage" ? fmt.bytes(FLEET.totals.candidate_bytes) : fmt.k(v.usd_yr) + "/yr";
    return `<div class="snap"><div class="t">${m[0]}</div><div class="n">${v.count}</div><div class="d">devices flagged · ${val}${v.kwh_yr ? " · " + fmt.n(v.kwh_yr) + " kWh" : ""}</div></div>`;
  }).join("");
}

// ------------------------------------------------------------------ guided view: See -> Compare -> Decide
let GUIDE_DEV = null, GUIDE_MC = null;
function guideCandidates() {
  const acts = (FLEET.actions || []).filter((x) => x.options && x.options.length > 1);
  const seen = new Set(), out = [];
  for (const a of acts) if (!seen.has(a.device + a.lever)) { seen.add(a.device + a.lever); out.push(a); }
  return out.slice(0, 25);
}
// ------------------------------------------------------------------ Options (packages) and grouped Compare
let PKG_ID = "recommended", FIND_FILTER = null;
const EXCL = {};   // package id -> Set of excluded group (option) names: the user's own combination
// ------------------------------------------------------------------ Custom package: any action group from any package
// One device gets one option: when ticked groups overlap, the group ticked first keeps the device.
let CUSTOM_ORDER = null;
try { CUSTOM_ORDER = JSON.parse(localStorage.getItem("gs_custom") || "null"); } catch (e) { CUSTOM_ORDER = null; }
const saveCustom = () => { try { localStorage.setItem("gs_custom", JSON.stringify(CUSTOM_ORDER)); } catch (e) {} };
const serverPkgs = () => (FLEET && FLEET.packages && FLEET.packages.packages) || [];
function unionGroups() {
  const m = new Map();
  serverPkgs().forEach((p) => p.items.forEach((it) => {
    if (!m.has(it.option)) m.set(it.option, { option: it.option, items: new Map(), pkgs: new Set() });
    const g = m.get(it.option); g.items.set(it.key, it); g.pkgs.add(p.name);
  }));
  return [...m.values()];
}
function groupsOf(items) {
  const by = new Map();
  items.forEach((it) => { if (!by.has(it.option)) by.set(it.option, []); by.get(it.option).push(it); });
  const cnt = (arr, f) => arr.reduce((o, x) => { const k = f(x); o[k] = (o[k] || 0) + 1; return o; }, {});
  return [...by.entries()].map(([option, its]) => {
    const usd = its.reduce((a, i) => a + i.usd_yr, 0), one = its.reduce((a, i) => a + i.one_off, 0);
    const risks = Object.entries(cnt(its.flatMap((i) => i.cons), (c) => c)).sort((a, b) => b[1] - a[1]).slice(0, 3).map((x) => x[0]);
    return { option, levers: [...new Set(its.map((i) => i.lever))], count: its.length, keys: its.map((i) => i.key), devices: its.map((i) => i.device),
      types: cnt(its, (i) => i.type || "other"), sites: cnt(its, (i) => i.site || "-"), usd_yr: Math.round(usd), kg_co2e_yr: Math.round(its.reduce((a, i) => a + i.kg_co2e_yr, 0)),
      kwh_yr: Math.round(its.reduce((a, i) => a + i.kwh_yr, 0)), one_off: Math.round(one), payback_months: usd > 0 && one > 0 ? Math.round(10 * one / (usd / 12)) / 10 : (usd > 0 ? 0 : null),
      confidence: cnt(its, (i) => i.confidence), risks };
  }).sort((a, b) => b.kg_co2e_yr - a.kg_co2e_yr || b.usd_yr - a.usd_yr);
}
function customPkg() {
  const U = unionGroups(); if (!U.length) return null;
  if (!CUSTOM_ORDER) { const rec = serverPkgs().find((p) => p.id === "recommended"); CUSTOM_ORDER = rec ? rec.groups.map((g) => g.option) : []; }
  const names = new Set(U.map((g) => g.option)); CUSTOM_ORDER = CUSTOM_ORDER.filter((o) => names.has(o));
  const taken = new Map(), overlap = new Map();
  CUSTOM_ORDER.forEach((o) => { const g = U.find((x) => x.option === o); g.items.forEach((it, k) => { if (!taken.has(k)) taken.set(k, it); else if (taken.get(k).option !== o) overlap.set(k, taken.get(k)); }); });
  const items = [...taken.values()], flagged = FLEET.packages.flagged || {}, cov = {};
  items.forEach((i) => { cov[i.lever] = (cov[i.lever] || 0) + 1; });
  const lever_share = {}; Object.keys(flagged).forEach((l) => { lever_share[l] = Math.round(1000 * (cov[l] || 0) / flagged[l]) / 1000; });
  const groups = groupsOf(items), usd = items.reduce((a, i) => a + i.usd_yr, 0);
  return { id: "custom", name: "Custom", why: "Your own combination: tick any action group from any package. A device in two ticked groups is counted once, with the group ticked first.",
    devices: items.length, levers: Object.keys(cov), lever_share, model_flags: [], usd_yr: Math.round(usd), groups, items,
    risks: groupsOf(items).flatMap((g) => g.risks).slice(0, 3), union: U, overlap };
}
function customTable(p, el) {
  const ticked = new Set(CUSTOM_ORDER), types = (m) => Object.entries(m).map(([k, v]) => `${v} ${k}${v > 1 ? "s" : ""}`).join(", ");
  const rows = p.union.map((g) => ({ g, s: groupsOf([...g.items.values()])[0] })).sort((a, b) => (ticked.has(b.g.option) - ticked.has(a.g.option)) || b.s.kg_co2e_yr - a.s.kg_co2e_yr);
  el.innerHTML = `<thead><tr><th>Include</th><th>Action</th><th>In packages</th><th>Devices</th><th class="num">$/yr</th><th class="num">kg CO₂e/yr</th><th class="num">One-off</th><th class="num">Payback</th><th>Confidence</th></tr></thead><tbody>` +
    rows.map(({ g, s }, i) => `<tr data-i="${i}" class="${ticked.has(g.option) ? "" : "off"}"><td><input type="checkbox" data-opt="${esc(g.option)}" ${ticked.has(g.option) ? "checked" : ""} aria-label="Include"></td>
      <td><b>${esc(g.option)}</b></td><td class="small">${[...g.pkgs].map((n) => `<span class="pkgtag">${esc(n)}</span>`).join(" ")}</td>
      <td><b>${s.count}</b> <span class="small muted">${esc(types(s.types))}</span></td><td class="num">${fmt.usd(s.usd_yr)}</td><td class="num">${s.kg_co2e_yr ? fmt.n(s.kg_co2e_yr) : "-"}</td>
      <td class="num">${fmt.usd(s.one_off)}</td><td class="num">${s.payback_months === null ? "-" : fmt.n(s.payback_months, 1) + " mo"}</td>
      <td style="min-width:90px">${confBar(s.confidence)}<span class="small">${s.confidence.High || 0} High · ${s.confidence.Medium || 0} Med</span></td></tr>`).join("") + "</tbody>";
  el.querySelectorAll("tbody tr[data-i]").forEach((tr) => tr.addEventListener("click", (e) => {
    if (e.target.tagName === "INPUT") return;
    const { s } = rows[Number(tr.dataset.i)]; openGroup(p, s);
  }));
  el.querySelectorAll("input[data-opt]").forEach((cb) => cb.addEventListener("change", () => {
    const o = cb.dataset.opt;
    CUSTOM_ORDER = CUSTOM_ORDER.filter((x) => x !== o); if (cb.checked) CUSTOM_ORDER.push(o);
    saveCustom(); renderOptions(); renderGuide(); renderSummary();
  }));
}
function customCopy(id) {
  const src = serverPkgs().find((p) => p.id === id);
  CUSTOM_ORDER = id === "empty" ? [] : (src ? src.groups.map((g) => g.option) : []);
  saveCustom(); PKG_ID = "custom"; renderOptions(); renderGuide(); renderSummary();
}

const pkgList = () => { const sp = serverPkgs(); if (!sp.length) return []; const c = customPkg(); return c ? sp.concat([c]) : sp; };
const curPkg = () => pkgList().find((p) => p.id === PKG_ID) || pkgList()[0];
function pkgSel(p) {
  const ex = EXCL[p.id] || new Set(), gs = p.groups.filter((g) => !ex.has(g.option));
  const usd = gs.reduce((a, g) => a + g.usd_yr, 0), one = gs.reduce((a, g) => a + g.one_off, 0);
  const conf = {}; gs.forEach((g) => Object.entries(g.confidence).forEach(([k, v]) => { conf[k] = (conf[k] || 0) + v; }));
  const n = gs.reduce((a, g) => a + g.count, 0);
  return { groups: gs, devices: n, usd, one, kg: gs.reduce((a, g) => a + g.kg_co2e_yr, 0), kwh: gs.reduce((a, g) => a + g.kwh_yr, 0),
    pb: usd > 0 && one > 0 ? one / (usd / 12) : (usd > 0 ? 0 : null), conf, custom: ex.size > 0,
    levers: [...new Set(gs.flatMap((g) => g.levers))] };
}
function pkgModel(p) {
  // the business-case inputs for this package: each lever scaled by the share of its flagged devices the package covers
  const sh = p.lever_share || {}, sel = pkgSel(p), inSel = (l) => sel.levers.includes(l);
  const f = (l) => (inSel(l) ? sh[l] || 0 : 0);
  const rs = (f("rightsize") * ((FLEET.packages.flagged || {}).rightsize || 1) + f("replace") * ((FLEET.packages.flagged || {}).replace || 0)) /
    (((FLEET.packages.flagged || {}).rightsize || 1) + ((FLEET.packages.flagged || {}).replace || 0));
  return { ...M, on_power: M.on_power && f("power") > 0, on_srv: M.on_srv && f("consolidate") > 0, on_ext: M.on_ext && f("extend") > 0,
    on_rs: M.on_rs && rs > 0, on_sto: M.on_sto && f("storage") > 0,
    pm_units: M.pm_units * (f("power") || 1), srv_units: M.srv_units * (f("consolidate") || 1), migration: M.migration * (f("consolidate") || 1),
    ext_units: M.ext_units * (f("extend") || 1), rs_units: M.rs_units * (rs || 1) };
}
function pkgFlags(p) { const m = pkgModel(p); return { on_power: m.on_power, on_srv: m.on_srv, on_ext: m.on_ext, on_rs: m.on_rs, on_sto: m.on_sto }; }
function pkgOrg(p) { return pkgSel(p).usd ? model(pkgModel(p)) : null; }
const confBar = (c) => { const t = (c.High || 0) + (c.Medium || 0) + (c.Low || 0) || 1;
  return `<div class="confbar" title="${c.High || 0} High · ${c.Medium || 0} Medium confidence"><div class="H" style="width:${100 * (c.High || 0) / t}%"></div><div class="M" style="width:${100 * (c.Medium || 0) / t}%"></div></div>`; };
function pkgCard(p, compact) {
  const s = pkgSel(p), o = pkgOrg(p), hi = Math.round(100 * (s.conf.High || 0) / (s.devices || 1));
  return `<button class="pkg ${p.id === PKG_ID ? "sel" : ""}" data-pkg="${p.id}"><h4>${esc(p.name)}${s.custom ? " (your selection)" : ""}</h4>
    <div class="big">${fmt.usd(s.usd)}/yr</div>
    <div class="m">${fmt.n(s.kg)} kg CO₂e/yr · ${fmt.n(s.kwh)} kWh/yr<br>${s.devices} devices · one-off ${fmt.usd(s.one)} · payback ${s.pb === null ? "-" : fmt.n(s.pb, 1) + " mo"}</div>
    ${confBar(s.conf)}<div class="m">${hi}% High confidence</div>
    ${!compact && p.risks.length ? `<div class="m"><b>Main risks:</b> ${p.risks.map(esc).join(" · ")}</div>` : ""}
    <div class="org">Organization (scaled): <b>${o ? fmt.k(o.gross) + "/yr" : "-"}</b>${o && o.pb !== null ? ` · payback ${o.pb.toFixed(2)} yrs` : ""}</div>
    <div class="why">${esc(p.why)}</div></button>`;
}
function groupsTable(p, el, opts = {}) {
  const ex = EXCL[p.id] || new Set();
  const rows = opts.limit ? p.groups.slice(0, opts.limit) : p.groups;
  const st = (g) => { const c = {}; g.keys.forEach((k) => { const v = STATUS[k] || "Proposed"; c[v] = (c[v] || 0) + 1; }); return Object.entries(c).map(([k, v]) => `${v} ${k.toLowerCase()}`).join(" · "); };
  const types = (g) => Object.entries(g.types).map(([k, v]) => `${v} ${k}${v > 1 ? "s" : ""}`).join(", ");
  el.innerHTML = `<thead><tr>${opts.checks ? "<th>Include</th>" : ""}<th>Action</th><th>Devices</th><th class="num">$/yr</th><th class="num">kg CO₂e/yr</th><th class="num">One-off</th><th class="num">Payback</th><th>Confidence</th><th>Status</th>${opts.compact ? "" : "<th>Main risks</th>"}</tr></thead><tbody>` +
    rows.map((g, i) => `<tr data-i="${i}" class="${ex.has(g.option) ? "off" : ""}">${opts.checks ? `<td><input type="checkbox" data-opt="${esc(g.option)}" ${ex.has(g.option) ? "" : "checked"} aria-label="Include"></td>` : ""}
      <td><b>${esc(g.option)}</b></td><td><b>${g.count}</b> <span class="small muted">${esc(types(g))}</span></td>
      <td class="num">${fmt.usd(g.usd_yr)}</td><td class="num">${g.kg_co2e_yr ? fmt.n(g.kg_co2e_yr) : "-"}</td><td class="num">${fmt.usd(g.one_off)}</td>
      <td class="num">${g.payback_months === null ? "-" : fmt.n(g.payback_months, 1) + " mo"}</td><td style="min-width:90px">${confBar(g.confidence)}<span class="small">${g.confidence.High || 0} High · ${g.confidence.Medium || 0} Med</span></td>
      <td class="small">${esc(st(g))}</td>${opts.compact ? "" : `<td class="small">${g.risks.map(esc).join("; ")}</td>`}</tr>`).join("") +
    (opts.limit && p.groups.length > opts.limit ? `<tr><td colspan="9" class="muted small">+ ${p.groups.length - opts.limit} more groups on the Options page</td></tr>` : "") + "</tbody>";
  el.querySelectorAll("tbody tr[data-i]").forEach((tr) => tr.addEventListener("click", (e) => {
    if (e.target.tagName === "INPUT") return;
    openGroup(p, rows[Number(tr.dataset.i)]);
  }));
  el.querySelectorAll("input[data-opt]").forEach((cb) => cb.addEventListener("change", () => {
    EXCL[p.id] = EXCL[p.id] || new Set();
    if (cb.checked) EXCL[p.id].delete(cb.dataset.opt); else EXCL[p.id].add(cb.dataset.opt);
    renderOptions(); renderGuide();
  }));
}
function openGroup(p, g) {
  FIND_FILTER = { label: `${g.option} · ${p.name} package`, keys: new Set(g.keys), option: g.option };
  ["aLever", "aOwner", "aStatus"].forEach((id) => { $(id).value = ""; });
  showTab("actions"); window.scrollTo(0, 0);
}
function bindPkgCards(el) {
  el.querySelectorAll("[data-pkg]").forEach((b) => b.addEventListener("click", () => { PKG_ID = b.dataset.pkg; renderOptions(); renderGuide(); }));
}
function renderOptions() {
  const p = curPkg(); if (!p || !$("pkgCards")) return;
  $("pkgCards").innerHTML = pkgList().map((x) => pkgCard(x, false)).join(""); bindPkgCards($("pkgCards"));
  $("pkgName").textContent = p.name;
  const s = pkgSel(p);
  $("customBar").hidden = p.id !== "custom";
  if (p.id === "custom") {
    $("pkgCount").textContent = `${CUSTOM_ORDER.length} of ${p.union.length} groups ticked · ${s.devices} devices`;
    customTable(p, $("pkgGroups"));
    const ov = p.overlap;
    $("customOverlap").innerHTML = ov.size ? `<span class="warnpill">${ov.size} devices are in two ticked groups; each is counted once, with the group ticked first.</span> <a href="#" id="ovShow">Show them</a>` : "";
    if (ov.size) $("ovShow").onclick = (e) => { e.preventDefault(); const map = {}; ov.forEach((it, k) => { map[k] = it.option; });
      FIND_FILTER = { label: "Devices in two ticked groups (Custom package)", keys: new Set(ov.keys()), option: null, map }; showTab("actions"); };
  } else {
    $("pkgCount").textContent = `${s.groups.length} of ${p.groups.length} groups · ${s.devices} devices`;
    groupsTable(p, $("pkgGroups"), { checks: true });
  }
  const ne = (FLEET.packages.needs_evidence || []).length;
  $("pkgEvidence").textContent = ne ? `Needs more evidence first (not counted): ${ne} devices.` : "Every flagged device has enough evidence for at least one option.";
}
function applyPkgToModel(p) {
  M = pkgModel(p); $("modelInputs").innerHTML = ""; showTab("business");
}
$("pkgToBiz").addEventListener("click", () => { const p = curPkg(); if (p) applyPkgToModel(p); });
function chosenOption(key) {
  if (FIND_FILTER && FIND_FILTER.keys.has(key)) return FIND_FILTER.map ? FIND_FILTER.map[key] : FIND_FILTER.option;
  const p = curPkg(), it = p && p.items.find((i) => i.key === key);
  return it ? it.option : null;
}

function renderGuide() {
  if (!$("guideSee")) return;
  const b = FLEET.baseline, q = b ? b.data_quality : null, t = FLEET.totals;
  if (b) {
    $("guideSee").innerHTML = [
      kpi("IT carbon now", fmt.n(b.total_t, 1) + " t CO₂e/yr", `${b.devices} monitored systems · each on its own grid`),
      kpi("Electricity", fmt.n(b.kwh_yr / 1000, 1) + " MWh/yr", "includes cooling overhead (PUE)"),
      kpi("Expenses", fmt.k(b.cost_usd) + "/yr", "electricity + cloud/colo bills"),
      kpi("Evidence quality", `${t.evidence_ok} of ${t.systems}`, `systems with enough data · power metered ${q.power_measured}, modelled ${q.power_modelled}, missing ${q.power_missing}`),
    ].join("");
    const top = [...b.by_class].sort((x, y) => y.total_t - x.total_t).slice(0, 5);
    $("guideSeeTop").innerHTML = "<b>Where the carbon is:</b> " + top.map((r) => `${esc(r.class)} ${fmt.n(100 * r.total_t / (b.total_t || 1))}%`).join(" · ") +
      ` · <b>${fmt.n(b.scope3_t, 1)} t</b> of the total is Scope 3 (making devices, cloud services).`;
  }
  const p = curPkg();
  if (!p) { $("guidePkgs").innerHTML = '<p class="muted">No flagged devices yet. Wait for more data.</p>'; return; }
  $("guidePkgs").innerHTML = pkgList().map((x) => pkgCard(x, true)).join(""); bindPkgCards($("guidePkgs"));
  $("guidePkgName").textContent = p.name + (pkgSel(p).custom ? " (your selection)" : ""); $("guidePkgName2").textContent = $("guidePkgName").textContent;
  groupsTable(p, $("guideGroups"), { compact: true, limit: 6 });
  const ne = (FLEET.packages.needs_evidence || []).length;
  $("guideEvidence").textContent = ne ? `${ne} devices need more evidence first and are not counted.` : "";
  const R = pkgOrg(p) || model(M), mm = pkgModel(p);
  GUIDE_MC = p.id === "recommended" && !pkgSel(p).custom ? monteCarloSummary(M) : null;
  const be = breakEvenShare(mm);
  $("guideDecide").innerHTML = [
    kpi("Start-up cost", fmt.k(R.init), "build, rollout, migration, meters"),
    kpi("Savings / yr", fmt.k(R.gross), `${fmt.n(R.kwh / 1000, 0)} MWh · ${fmt.n(R.t, 1)} t CO₂e`, "good"),
    kpi("Payback", R.pb !== null ? R.pb.toFixed(2) + " yrs" : "beyond horizon", "year 1 counts half the savings", R.pb !== null && R.pb < 3 ? "good" : "warn"),
    kpi(`NPV (${M.years} yrs, ${M.discount}%)`, fmt.k(R.npv), `ROSI ${fmt.n(R.rosi * 100)}%`, R.npv >= 0 ? "good" : "bad"),
    kpi("How sure (5,000 runs)", GUIDE_MC ? `${fmt.k(GUIDE_MC.p10)}–${fmt.k(GUIDE_MC.p90)}` : "see Business case", GUIDE_MC ? `NPV P10–P90 · ${fmt.n(GUIDE_MC.pos * 100)}% of runs positive` : "Monte Carlo runs on the full plan", "good"),
    kpi("Break-even", fmt.n(be * 100) + "%", "of the expected savings"),
  ].join("");
}
function monteCarloSummary(m) {
  try { const r = monteCarlo(m); return { p10: r.s.npv.p10, p90: r.s.npv.p90, pos: r.pos }; } catch (e) { return null; }
}
$("guideToBiz").addEventListener("click", () => { const p = curPkg(); if (p) applyPkgToModel(p); else showTab("business"); });
$("guideToOptions").addEventListener("click", () => showTab("options"));

// ------------------------------------------------------------------ fleet table
["fType", "fState", "fLever", "fSearch", "fHost", "fGrid"].forEach((id) => $(id).addEventListener("input", renderFleet));
document.querySelectorAll("#fleetTable th[data-k]").forEach((th) => th.addEventListener("click", () => {
  SORT = { k: th.dataset.k, dir: SORT.k === th.dataset.k ? -SORT.dir : 1 }; renderFleet();
}));
function sortVal(d, k) {
  if (k === "pattern") return d.pattern ? d.pattern.pattern : "~";
  if (k === "region") return ((d.location || {}).region || "") + ((d.location || {}).site || "");
  if (k === "grid") return (d.location || {}).kg_per_kwh || 0;
  if (k === "cpu95") return d.cpu ? d.cpu.p95 : -1; if (k === "mem95") return d.mem ? d.mem.p95 : -1; if (k === "gpu95") return d.gpu ? d.gpu.p95 : -1;
  const v = d[k]; return v === null || v === undefined ? -1 : v;
}
function renderFleet() {
  if (!FLEET) return;
  const ft = $("fType").value, fs = $("fState").value, fl = $("fLever").value, q = $("fSearch").value.toLowerCase(), fh = $("fHost").value, fg = $("fGrid").value;
  let rows = FLEET.devices.filter((d) => (!ft || d.type === ft) && (!fs || d.state_now === fs) && (!fl || d.flags.some((f) => f.lever === fl))
    && (!fh || (d.location || {}).hosting === fh) && (!fg || (d.location || {}).label === fg)
    && (!q || [d.id, d.role, d.os, (d.location || {}).site, (d.location || {}).region].join(" ").toLowerCase().includes(q)));
  if (SORT.k) rows = rows.slice().sort((a, b) => { const x = sortVal(a, SORT.k), y = sortVal(b, SORT.k); return (x > y ? 1 : x < y ? -1 : 0) * SORT.dir; });
  $("fleetCount").textContent = `${rows.length} of ${FLEET.devices.length} systems`;
  $("fleetTable").querySelector("tbody").innerHTML = rows.map((d) => `
    <tr data-id="${esc(d.id)}">
      <td class="sys"><b>${esc(d.id)}<span class="src ${d.source === "agent" ? "agent" : ""}">${d.source === "agent" ? "real" : "sim"}</span>${d.sensitive ? '<span class="src sens" title="Holds sensitive data">sensitive</span>' : ""}</b><span>${esc(d.role || d.os)}</span></td>
      <td>${esc(d.type)}${(d.location || {}).external ? `<br><span class="small muted">${esc(d.location.hosting)} · ${esc(d.location.hosting_location || "")}</span>` : ""}</td>
      <td class="small">${esc((d.location || {}).region || "-")}<br><span class="muted">${esc((d.location || {}).site || "")}</span></td>
      <td>${glabel((d.location || {}).label)}<br><span class="small muted">${esc((d.location || {}).grid || "")}</span></td>
      <td><span class="st" style="background:${STATE_COLORS[d.state_now] || "#999"}">${esc(d.state_now)}</span></td>
      <td class="num">${fmt.pct(d.cpu_now)}</td><td class="num">${d.cpu ? fmt.pct(d.cpu.p95) : "-"}</td>
      <td class="num">${d.mem ? fmt.pct(d.mem.p95) : "-"}</td><td class="num">${d.gpu ? fmt.pct(d.gpu.p95) : "-"}</td>
      <td class="num">${d.watts_now !== null && d.watts_now !== undefined ? fmt.n(d.watts_now) : "-"}</td>
      <td class="num">${fmt.n(d.coverage * 100)}%</td>
      <td>${d.pattern ? `<span class="ptag ${d.pattern.unusual ? "u" : ""}" title="confidence ${d.pattern.confidence}">${esc(d.pattern.pattern)}${d.pattern.unusual ? " · unusual" : ""}</span>` : `<span class="muted small">needs more data</span>`}</td>
      <td>${d.flags.map((f) => `<span class="chip ${f.lever}" title="${esc(f.reason)}">${esc(f.label)}</span>`).join("")}${d.alerts.map((a) => `<span class="chip replace" title="${esc(a.text)}">alert</span>`).join("")}</td>
    </tr>`).join("") || `<tr><td colspan="13">No systems match these filters.</td></tr>`;
  $("fleetTable").querySelectorAll("tbody tr[data-id]").forEach((tr) => tr.addEventListener("click", () => openDevice(tr.dataset.id)));
}

// ------------------------------------------------------------------ device drawer
$("dClose").addEventListener("click", () => { $("drawer").hidden = true; DEV_SELECTED = null; });
async function openDevice(id, refresh) {
  const d = FLEET.devices.find((x) => x.id === id); if (!d) return;
  DEV_SELECTED = id; $("drawer").hidden = false;
  $("dTitle").textContent = d.id; $("dRole").textContent = `${d.role || ""} · ${d.type} · ${d.os} · ${d.source === "agent" ? "real agent" : "simulated"}`;
  const dur = d.durations, span = Object.values(dur).reduce((a, b) => a + b, 0) || 1, inv = d.inventory || {}, pol = d.power_policy || {}, loc = d.location || {}, fp = d.footprint || {};
  $("dBody").innerHTML = `
    <div class="kv">
      <div><span>CPU now / mean / P95 / peak</span>${fmt.pct(d.cpu_now)} / ${d.cpu.mean} / ${d.cpu.p95} / ${d.cpu.peak}</div>
      <div><span>Memory mean / P95 / peak</span>${d.mem.mean} / ${d.mem.p95} / ${d.mem.peak}%</div>
      <div><span>GPU P95 / peak</span>${d.gpu ? d.gpu.p95 + " / " + d.gpu.peak + "%" : "no GPU reported"}</div>
      <div><span>Power now / average</span>${d.watts_now ?? "-"} W / ${d.avg_watts ?? "-"} W <small class="muted">(${esc(d.power_basis || "not configured")})</small></div>
      <div><span>Est. annual energy</span>${d.annual_kwh_est !== null ? fmt.n(d.annual_kwh_est) + " kWh" : "needs a watt model"}</div>
      <div><span>Evidence</span>${d.samples} samples · ${fmt.dur(d.span_s)} · ${fmt.n(d.coverage * 100)}% coverage · ${d.evidence_ok ? "sufficient" : "insufficient"}</div>
      <div><span>Specs</span>${d.specs.cpu_count || "?"} cores · ${d.specs.memory_gb} GB RAM · ${d.specs.disk_gb} GB disk${d.specs.gpus.length ? " · " + esc(d.specs.gpus.join(", ")) : ""}</div>
      <div><span>Security</span>${d.sensitive ? "<b>sensitive data</b> (tagged by " + (d.sensitive_by === "admin" ? "admin in the dashboard" : "device admin at install") + ") · " : "not tagged sensitive · "}${d.encryption ? "disk " + esc(String(d.encryption.status).replace("_", " ")) + (d.encryption.method ? " (" + esc(d.encryption.method) + ")" : "") : "encryption not reported"}</div>
      <div><span>Inventory</span>${inv.purchase_year ? "bought " + inv.purchase_year + (inv.age_years ? " (" + inv.age_years + " yrs)" : "") : "not declared"}${inv.battery_health_percent !== undefined ? " · battery " + inv.battery_health_percent + "%" : ""}${inv.support_ok === false ? " · support ending" : ""}</div>
      <div><span>Power policy</span>${esc(pol.plan || "not collected")} · sleep after ${pol.sleep_after_minutes ? pol.sleep_after_minutes + " min" : "<b>never / unknown</b>"}</div>
      <div><span>Idle with no user</span>${d.idle_no_user_s !== null ? fmt.dur(d.idle_no_user_s) : "presence not reported"}</div>
      <div><span>Owned by</span>${esc(loc.site || "-")} · ${esc(loc.region || "-")} <small class="muted">(your organisation's site and region)</small></div>
      <div><span>Hosted at</span>${esc(loc.hosting_location || "On site")} · ${esc(loc.hosting || "")}${loc.provider ? " · " + esc(loc.provider) + " " + esc(loc.cloud_region || "") : ""}</div>
      <div><span>Grid</span>${esc(loc.grid || "-")} ${esc(loc.grid_name || "")} · ${loc.kg_per_kwh ?? "-"} kg CO₂e/kWh ${glabel(loc.label)}${mixbar(loc.mix)}</div>
      <div><span>Facility</span>PUE ${loc.pue ?? "-"} <small class="muted">(${esc(loc.facility_basis || "")})</small></div>
      <div><span>Annual footprint</span>${fp.facility_kwh_yr !== undefined ? `${fmt.n(fp.facility_kwh_yr)} kWh · ${fmt.n(fp.kg_co2e_yr)} kg CO₂e · ${fmt.usd(fp.total_cost_usd_yr)}${fp.energy_in_bill ? " (bill)" : ""}` : "needs a watt model"}</div>
      <div><span>AI usage pattern</span>${d.pattern ? esc(d.pattern.pattern) + " (confidence " + d.pattern.confidence + ")" + (d.pattern.unusual ? " · <b>unusual</b>" : "") : "needs a full day of data"}</div>
    </div>
    <div class="muted small">Operating-state time in window</div>
    <div class="durbar">${Object.entries(dur).filter(([, v]) => v > 0).map(([k, v]) => `<div class="s-${k}" style="width:${100 * v / span}%" title="${k} ${fmt.dur(v)}"></div>`).join("")}</div>
    <div class="legend">${Object.entries(dur).map(([k, v]) => `<span><span class="sw" style="background:${STATE_COLORS[k]}"></span>${k} ${fmt.dur(v)}</span>`).join("")}</div>
    ${d.flags.map((f) => `<div class="flagbox"><b>${esc(f.label)}</b> · ${esc(f.reason)}${f.usd_yr ? ` · <b>${fmt.usd(f.usd_yr)}/yr</b>` : ""}${f.kwh_yr ? ` · ${fmt.n(f.kwh_yr)} kWh/yr` : ""}${f.tco2_yr ? ` · ${fmt.n(f.tco2_yr * 1000)} kg CO₂e/yr` : ""}${f.action ? `<div class="act"><b>Action:</b> ${esc(f.action)} <br><b>Owner:</b> ${esc(f.owner)} · <b>Verify:</b> ${esc(f.verify)}</div>` : ""}${f.options ? optionsHtml(f) : ""}</div>`).join("")}
    ${d.alerts.map((a) => `<div class="flagbox" style="background:#F9E3DF"><b>Alert</b> · ${esc(a.text)}</div>`).join("")}`;
  try {
    const h = await api("/api/history" + qs("&device=" + encodeURIComponent(id)));
    lineChart($("devChart"), h.points, [{ key: "cpu", color: "#2E7D5B" }, { key: "mem", color: "#4F7A9A" }, { key: "gpu", color: "#D9932B" }, { key: "watts", color: "#B5473A" }], { unit: "%", right: "watts" });
  } catch (e) { /* drawer still useful without chart */ }
  void refresh;
}

// ------------------------------------------------------------------ levers tab
function renderLevers() {
  const L = FLEET.levers;
  const why = {
    power: "Scales to the organisation as 'desktops without verified sleep' in the Business case. FEMP reference: an ENERGY STAR desktop uses 294 kWh/yr with power management off vs 54 kWh on.",
    consolidate: "Never consolidate onto a host with a resource-pressure alert. Validate dependencies, licensing and owners first; ENERGY STAR estimates $500 licence + $1,500 maintenance saved per removed server.",
    extend: "Manufacturing is ~67.5% of a business laptop's lifecycle CO₂e (Dell Latitude 5450 PCF). Each one-year extension avoids buying one device that year.",
    rightsize: "Applies to the next purchase only; nothing is taken from current users. Accessibility and specialist needs are always exempt.",
    storage: "Stale is not the same as unneeded: research, legal and backup retention rules apply. Owners decide; GreenSight never deletes.",
    replace: "These devices are due and fail a workload, battery or support test, so extending them would hurt service. Buy EPEAT/ENERGY STAR, right-sized replacements and recycle via R2v3/e-Stewards.",
  };
  $("leverCards").innerHTML = Object.keys(LEVER_META).map((k) => {
    const v = L[k], m = LEVER_META[k];
    return `<div class="card lever"><h3>${m[0]} <span class="pill">${v.count} flagged</span></h3>
      <div class="muted small">${m[1]}</div>
      <div class="nums">${k === "storage" ? `<div><b>${fmt.bytes(FLEET.totals.candidate_bytes)}</b>for owner review</div>` : k === "replace" ? `<div><b>${v.count}</b>devices to replace</div>` : `<div><b>${fmt.k(v.usd_yr)}</b>value / yr</div>`}<div><b>${fmt.n(v.kwh_yr)}</b>kWh / yr</div><div><b>${fmt.n(v.tco2_yr, 2)}</b>t CO₂e / yr</div></div>
      <ul>${v.devices.map((d) => `<li><b>${esc(d.id)}</b> - ${esc(d.reason)}</li>`).join("") || "<li class='muted'>No devices currently meet this rule.</li>"}</ul>
      <div class="why">${why[k]}</div>
      ${FLEET.playbook && FLEET.playbook[k] ? `<div class="actionbox"><b>Action:</b> ${esc(FLEET.playbook[k].action)}<br><b>Owner:</b> ${esc(FLEET.playbook[k].owner)} · <b>Carbon:</b> ${esc(FLEET.playbook[k].scope)}<br><b>Verify:</b> ${esc(FLEET.playbook[k].verify)}</div>` : ""}</div>`;
  }).join("");
}


// ------------------------------------------------------------------ action plan
// ------------------------------------------------------------------ shared action statuses (server), Findings drawer
const STATUS = {}, STATUS_META = {};
const STATUSES = ["Proposed", "Approved", "Done", "Verified", "Rejected"];
async function loadStatuses() {
  try {
    const r = await api("/api/actions/status");
    Object.keys(STATUS).forEach((k) => delete STATUS[k]);
    Object.entries(r.statuses || {}).forEach(([k, v]) => { STATUS[k] = v.status; STATUS_META[k] = v; });
  } catch (e) { /* shown by the main status line */ }
}
async function saveStatus(key, status, extra = {}) {
  if (!ADMIN) return { ok: false, data: { error: "Admin token needed: unlock it on the Notifications page or the Progress page" } };
  const r = await adminCall("/api/actions/status", { key, status, by: extra.by || "admin", owner: extra.owner, due: extra.due, note: extra.note });
  if (r.ok) { STATUS[key] = status; STATUS_META[key] = { ...(STATUS_META[key] || {}), status, ...extra }; }
  return r;
}
const akey = (a) => a.device + "|" + a.lever;
let FIND_KEY = null;
function openFinding(key, full) {
  const x = (FLEET.actions || []).find((a) => akey(a) === key);
  if (!x) return;
  FIND_KEY = key;
  const d = FLEET.devices.find((v) => v.id === x.device) || {}, loc = d.location || {}, dur = d.durations || {};
  const span = Object.values(dur).reduce((a, b) => a + b, 0) || 1, known = span - (dur.unknown || 0);
  $("fDrawer").hidden = false; $("fDrawer").classList.toggle("full", !!full);
  $("fTitle").textContent = x.device + " · " + x.label;
  $("fRole").textContent = `${x.role || x.type} · ${loc.site || ""} · grid ${loc.grid || "-"} · ${x.source === "agent" ? "real agent" : "simulated"}`;
  const ev = (label, v) => `<div>${esc(label)}<b>${v}</b></div>`;
  $("fSeeBody").innerHTML = `<p><b>Why it was flagged:</b> ${esc(x.reason)}</p><div class="evgrid">` +
    ev("Data coverage", fmt.n(100 * known / span) + "%") +
    ev("Usage pattern", d.pattern ? esc(d.pattern.pattern) + " (confidence " + d.pattern.confidence + ")" + (d.pattern.unusual ? " · unusual" : "") : "needs a full day of data") +
    ev("Average power", d.avg_watts ? fmt.n(d.avg_watts) + " W (" + (/meter|measured/i.test(d.power_basis || "") && !/model/i.test(d.power_basis || "") ? "measured" : "modelled") + ")" : "-") +
    ev("CPU (95th percentile)", d.cpu && d.cpu.p95 !== undefined ? fmt.n(d.cpu.p95, 1) + "%" : "-") +
    ev("Grid", `${esc(loc.grid || "-")} · ${loc.kg_per_kwh ? fmt.n(loc.kg_per_kwh, 3) + " kg/kWh" : ""}`) +
    ev("Owner", esc(x.owner || "-")) + `</div><p class="muted small">Unknown time is never counted as savings. <a href="#" id="fDev">Open the device detail</a></p>`;
  $("fCompareBody").innerHTML = x.options ? optionsHtml(x) : `<p>${esc(x.action)}</p>`;
  const m = STATUS_META[key] || {}, st = STATUS[key] || "Proposed";
  $("fActBody").innerHTML = `<div class="actform">
      <label>Chosen option<select id="fOpt">${(x.options || [{ name: x.recommended || x.action }]).map((o) => `<option ${o.name === (m.note || "").split(" | ")[0] || (!m.note && o.recommended) ? "selected" : ""}>${esc(o.name)}</option>`).join("")}</select></label>
      <label>Status<select id="fStatus">${STATUSES.map((o) => `<option ${o === st ? "selected" : ""}>${o}</option>`).join("")}</select></label>
      <label>Owner<input id="fOwner" value="${esc(m.owner || x.owner || "")}"></label>
      <label>Due date<input id="fDue" type="date" value="${esc(m.due || "")}"></label>
      <label style="grid-column:1/3">Your name<input id="fBy" placeholder="Who is recording this decision"></label></div>
    <p class="small"><b>Verify:</b> ${esc(x.verify)}. Status goes Proposed → Approved → Done → Verified (re-measured with the same data).</p>
    <button class="btn" id="fSave">Save decision</button> <span id="fMsg" class="muted small"></span>
    ${m.ts ? `<p class="muted small">Last change: ${esc(m.status)} by ${esc(m.by || "-")} on ${new Date(m.ts * 1000).toLocaleString()}</p>` : ""}`;
  $("fDev").onclick = (e) => { e.preventDefault(); openDevice(x.device); };
  $("fSave").onclick = async () => {
    const r = await saveStatus(key, $("fStatus").value, { owner: $("fOwner").value.trim(), due: $("fDue").value || null, note: $("fOpt").value, by: $("fBy").value.trim() || "admin" });
    $("fMsg").textContent = r.ok ? "Saved for everyone, and written to the audit log." : "Not saved: " + (r.data.error || r.status);
    if (r.ok) { renderActions(); renderSummary(); }
  };
}
$("fClose").addEventListener("click", () => { $("fDrawer").hidden = true; FIND_KEY = null; if (location.hash.startsWith("#finding=")) history.replaceState(null, "", location.pathname); });
$("fFull").addEventListener("click", () => { if (FIND_KEY) window.open(location.pathname + "#finding=" + encodeURIComponent(FIND_KEY), "_blank"); });

// ------------------------------------------------------------------ Progress: baseline snapshots (server)
let SNAPS = null;
async function loadProgress() {
  try { SNAPS = await api("/api/snapshots"); renderProgress(); renderSummary(); renderBaseline(); } catch (e) { /* main status line */ }
}
function baseSnap() { return SNAPS && SNAPS.snapshots.find((s) => s.id === SNAPS.baseline_id); }
function renderProgress() {
  if (!SNAPS) return;
  const list = SNAPS.snapshots, base = baseSnap(), last = list[0];
  const delta = (v, d = 1, unit = "") => v === undefined ? "" : `${v <= 0 ? "" : "+"}${fmt.n(v, d)}${unit}`;
  $("progKpis").innerHTML = !last ? kpi("Snapshots", 0, "the first is taken automatically once data arrives") : [
    kpi("Official baseline", base ? new Date(base.ts * 1000).toLocaleDateString() : "-", base ? `${fmt.n(base.total_t, 1)} t CO₂e · ${fmt.k(base.cost_usd)}/yr` : ""),
    kpi("Latest snapshot", new Date(last.ts * 1000).toLocaleDateString(), `${fmt.n(last.total_t, 1)} t CO₂e · ${fmt.k(last.cost_usd)}/yr`),
    kpi("Change since baseline", last.vs_baseline ? delta(last.vs_baseline.total_t, 1, " t") : "-", last.vs_baseline ? `cost ${delta(last.vs_baseline.cost_usd / 1000, 1, "k")} $/yr · ${delta(last.vs_baseline.kwh_yr / 1000, 1, " MWh")}` : "same snapshot", last.vs_baseline && last.vs_baseline.total_t < 0 ? "good" : ""),
    kpi("Snapshots", list.length, `${list.filter((s) => s.low_coverage).length} with low coverage`),
  ].join("");
  $("snapTable").innerHTML = `<thead><tr><th>Date</th><th>Label</th><th>Taken by</th><th>Coverage</th><th class="num">Devices</th><th class="num">t CO₂e/yr</th><th class="num">MWh/yr</th><th class="num">Cost/yr</th><th class="num">vs baseline</th><th></th></tr></thead><tbody>` +
    list.map((s) => `<tr class="${s.id === SNAPS.baseline_id ? "base" : ""}"><td class="small">${new Date(s.ts * 1000).toLocaleString()}</td>
      <td>${esc(s.label || "")}${s.id === SNAPS.baseline_id ? ' <span class="okpill">official baseline</span>' : ""}</td><td class="small">${esc(s.kind === "manual" ? s.taken_by : "automatic")}</td>
      <td>${fmt.n(s.coverage_pct)}%${s.low_coverage ? ' <span class="lowcov">low coverage</span>' : ""}</td><td class="num">${s.devices}</td>
      <td class="num">${fmt.n(s.total_t, 2)}</td><td class="num">${fmt.n(s.kwh_yr / 1000, 1)}</td><td class="num">${fmt.usd(s.cost_usd)}</td>
      <td class="num">${s.vs_baseline ? delta(s.vs_baseline.total_t, 2, " t") + "<br><span class='small'>" + delta(s.vs_baseline.cost_usd, 0) + " $</span>" : "-"}</td>
      <td class="adminonly">${s.id !== SNAPS.baseline_id ? `<button class="btn ghost small" data-base="${s.id}">Set as baseline</button>` : ""}</td></tr>`).join("") + "</tbody>";
  $("snapTable").querySelectorAll("[data-base]").forEach((b) => b.onclick = async () => {
    if (!snapAdmin()) return;
    const r = await adminCall("/api/snapshots/baseline", { id: Number(b.dataset.base), by: "admin" });
    $("snapMsg").textContent = r.ok ? "Official baseline changed (logged)." : "Not changed: " + (r.data.error || r.status);
    if (r.ok) loadProgress();
  });
  if (document.querySelector("#tab-progress.active")) progChart($("progChart"), list.slice().reverse());
}
function progChart(cv, pts) {
  const { ctx, w, h } = setupCanvas(cv); const L = 46, R = 54, T = 12, B = 26;
  ctx.font = "12px system-ui, sans-serif";
  if (!pts.length) { ctx.fillStyle = "#7A8C85"; ctx.fillText("No snapshots yet.", L, h / 2); return; }
  const tMax = Math.max(...pts.map((p) => p.total_t)) * 1.15 || 1, cMax = Math.max(...pts.map((p) => p.cost_usd / 1000)) * 1.15 || 1;
  const x = (i) => pts.length === 1 ? (L + w - R) / 2 : L + (w - L - R) * i / (pts.length - 1);
  ctx.strokeStyle = "#E3EAE6"; ctx.fillStyle = "#7A8C85"; ctx.lineWidth = 1;
  for (let i = 0; i <= 4; i++) {
    const y = T + (h - T - B) * i / 4; ctx.beginPath(); ctx.moveTo(L, y); ctx.lineTo(w - R, y); ctx.stroke();
    ctx.fillText(fmt.n(tMax * (1 - i / 4), 1) + " t", 2, y + 4); ctx.fillText("$" + fmt.n(cMax * (1 - i / 4), 0) + "k", w - R + 6, y + 4);
  }
  const step = Math.max(1, Math.ceil(pts.length / 6));
  pts.forEach((p, i) => { if (i % step === 0 || i === pts.length - 1) ctx.fillText(new Date(p.ts * 1000).toLocaleDateString(), Math.min(w - R - 60, Math.max(L - 10, x(i) - 30)), h - 6); });
  [["total_t", tMax, "#1F5F57", 1], ["cost_usd", cMax, "#C9861F", 1000]].forEach(([k, max, col, div]) => {
    ctx.strokeStyle = col; ctx.fillStyle = col; ctx.lineWidth = 2; ctx.beginPath();
    pts.forEach((p, i) => { const y = T + (h - T - B) * (1 - (p[k] / div) / max); if (i) ctx.lineTo(x(i), y); else ctx.moveTo(x(i), y); });
    ctx.stroke();
    pts.forEach((p, i) => { const y = T + (h - T - B) * (1 - (p[k] / div) / max); ctx.beginPath(); ctx.arc(x(i), y, p.low_coverage ? 5 : 3.5, 0, 6.3); p.low_coverage ? ctx.stroke() : ctx.fill(); });
  });
}
function snapAdmin() {
  const t = $("snapAdmin").value.trim();
  if (t) { ADMIN = t; try { sessionStorage.setItem("gs_admin", ADMIN); } catch (e) {} $("snapAdmin").value = ""; }
  if (!ADMIN) { $("snapMsg").textContent = "Enter the admin token first."; return false; }
  return true;
}
$("snapTake").addEventListener("click", async () => {
  if (!snapAdmin()) return;
  const r = await adminCall("/api/snapshots", { label: $("snapLabel").value.trim() || "Manual snapshot", by: "admin" });
  $("snapMsg").textContent = r.ok ? `Snapshot #${r.data.id} taken and logged.` : "Not taken: " + (r.data.error || r.status);
  if (r.ok) { $("snapLabel").value = ""; loadProgress(); }
});
$("snapCsv").addEventListener("click", () => {
  if (!SNAPS) return;
  const cols = ["id", "ts", "kind", "label", "taken_by", "coverage_pct", "low_coverage", "devices", "total_t", "scope2_t", "scope3_t", "kwh_yr", "cost_usd", "actions_done"];
  const q = (v) => '"' + String(v ?? "").replace(/"/g, '""') + '"';
  const lines = [cols.join(",")].concat(SNAPS.snapshots.map((s) => cols.map((c) => q(c === "ts" ? new Date(s.ts * 1000).toISOString() : s[c])).join(",")));
  const el = document.createElement("a"); el.href = URL.createObjectURL(new Blob([lines.join("\r\n")], { type: "text/csv" })); el.download = "greensight-snapshots.csv"; el.click();
});

// ------------------------------------------------------------------ Summary (leaders)
function renderSummary() {
  if (!FLEET || !$("sumKpis")) return;
  const b = FLEET.baseline || {}, t = FLEET.totals || {}, base = baseSnap();
  const ch = (now, was, d = 1, unit = "") => base ? `${now - was <= 0 ? "" : "+"}${fmt.n(now - was, d)}${unit} since baseline` : "baseline not taken yet";
  const cov = t.systems ? 100 * t.fresh / t.systems : 0;
  $("sumKpis").innerHTML = [
    kpi("IT carbon footprint", fmt.n(b.total_t, 1) + " t CO₂e/yr", ch(b.total_t || 0, base ? base.total_t : 0, 1, " t"), base && b.total_t < base.total_t ? "good" : ""),
    kpi("IT running cost", fmt.k(b.cost_usd) + "/yr", base ? ch((b.cost_usd || 0) / 1000, base.cost_usd / 1000, 1, "k $") : "electricity + cloud/colo bills"),
    kpi("Electricity", fmt.n((b.kwh_yr || 0) / 1000, 1) + " MWh/yr", base ? ch((b.kwh_yr || 0) / 1000, base.kwh_yr / 1000, 1, " MWh") : "incl. cooling (PUE)"),
    kpi("Data coverage", fmt.n(cov) + "%", cov < 95 ? "below 95%: some numbers are incomplete" : "enough evidence to trust the numbers", cov < 95 ? "bad" : "good"),
  ].join("");
  const waiting = (FLEET.actions || []).filter((x) => ["Proposed", "Approved"].includes(STATUS[akey(x)] || "Proposed")).sort((a, c) => (c.usd_yr || 0) - (a.usd_yr || 0));
  $("sumDecN").textContent = `${waiting.length} waiting · top 5 by value`;
  $("sumDec").innerHTML = `<thead><tr><th>System</th><th>Recommended</th><th class="num">$/yr</th><th class="num">kg CO₂e/yr</th><th>Confidence</th><th>Status</th></tr></thead><tbody>` +
    waiting.slice(0, 5).map((x) => `<tr data-k="${esc(akey(x))}"><td><b>${esc(x.device)}</b><br><span class="small">${esc(x.label)}</span></td><td class="small">${esc(x.recommended || x.action)}</td>
      <td class="num">${x.usd_yr ? fmt.usd(x.usd_yr) : "-"}</td><td class="num">${x.tco2_yr ? fmt.n(x.tco2_yr * 1000) : "-"}</td><td>${confPill(x.confidence)}</td><td>${esc(STATUS[akey(x)] || "Proposed")}</td></tr>`).join("") + "</tbody>";
  $("sumDec").classList.add("clickrow");
  $("sumDec").querySelectorAll("tbody tr").forEach((tr) => tr.onclick = () => openFinding(tr.dataset.k));
  const ex = (FLEET.exceptions || []).filter((e) => e.severity === "critical" || e.severity === "high");
  $("sumAttn").innerHTML = `<p><b>${ex.filter((e) => e.severity === "critical").length}</b> critical and <b>${ex.filter((e) => e.severity === "high").length}</b> high alerts open.</p>` +
    ex.slice(0, 3).map((e) => `<div class="attn ${e.severity}"><b>${esc(e.device)}</b>: ${esc(e.text)}</div>`).join("") || "<p>Nothing needs attention.</p>";
  const gd = $("guideDecide"); $("sumBiz").innerHTML = gd ? gd.innerHTML : "";
  const P = pkgList(), rec = P.find((x) => x.id === "recommended");
  if (P.length) {
    $("sumOpts").innerHTML = `<thead><tr><th>Package</th><th class="num">Organization $/yr</th><th class="num">Payback</th><th class="num">NPV (5 yrs)</th><th class="num">t CO₂e/yr (org)</th><th>Evidence</th></tr></thead><tbody>` +
      P.map((p) => { const o = pkgOrg(p), s = pkgSel(p); return `<tr data-pkg="${p.id}" class="${p.id === "recommended" ? "base" : ""}"><td><b>${esc(p.name)}</b>${p.id === "recommended" ? ' <span class="okpill">suggested</span>' : ""}<br><span class="small muted">${s.devices} monitored devices</span></td>
        <td class="num">${o ? fmt.k(o.gross) : "-"}</td><td class="num">${o && o.pb !== null ? o.pb.toFixed(2) + " yrs" : "does not pay back"}</td><td class="num">${o ? fmt.k(o.npv) : "-"}</td>
        <td class="num">${o ? fmt.n(o.t, 1) : "-"}</td><td style="min-width:110px">${confBar(s.conf)}<span class="small">${Math.round(100 * (s.conf.High || 0) / (s.devices || 1))}% High confidence</span></td></tr>`; }).join("") + "</tbody>";
    $("sumOpts").querySelectorAll("tr[data-pkg]").forEach((tr) => tr.onclick = () => { PKG_ID = tr.dataset.pkg; showTab("options"); });
    $("sumTop").innerHTML = rec ? "<b>Recommended package, biggest groups:</b><ul>" + rec.groups.slice(0, 4).map((g) => `<li>${esc(g.option)}: ${g.count} device${g.count > 1 ? "s" : ""}, ${fmt.usd(g.usd_yr)}/yr${g.kg_co2e_yr ? ", " + fmt.n(g.kg_co2e_yr) + " kg CO₂e" : ""}</li>`).join("") + "</ul>" : "";
  }
}
$("sumToFind").addEventListener("click", () => showTab("options"));
$("sumToAlerts").addEventListener("click", () => showTab("exceptions"));
$("sumToBiz").addEventListener("click", () => showTab("business"));
$("sumToOpts").addEventListener("click", () => showTab("options"));
document.querySelectorAll("[data-copy]").forEach((b) => b.addEventListener("click", () => customCopy(b.dataset.copy)));
const OPEN = {};
const confPill = (c) => c ? `<span class="conf ${esc(c.level)}" title="${esc(c.reasons.join("; "))}">${esc(c.level)} confidence</span>` : "";
const confWhy = (c) => c ? `<div class="confwhy"><b>Confidence ${esc(c.level)}:</b> ${esc(c.reasons.join(" · "))}</div>` : "";
function optionsHtml(f) {
  const ch = chosenOption(akey(f));
  return `<div class="why2"><b>Recommended: ${esc(f.recommended || "-")}</b> ${confPill(f.confidence)} · ${esc(f.why || "")}</div>${confWhy(f.confidence)}<div class="opts">` + f.options.map((o) => `
    <div class="opt ${o.recommended ? "rec" : ""} ${o.feasible ? "" : "nf"} ${o.name === ch ? "inpkg" : ""}">
      <h4>${esc(o.name)}${o.recommended ? '<span class="tag">recommended</span>' : ""}${o.name === ch ? '<span class="tag pk">in package</span>' : ""}${o.feasible ? "" : '<span class="tag no">not feasible</span>'}</h4>
      <div class="m"><span><b>${o.kg_co2e_yr === null ? "not claimed" : fmt.n(o.kg_co2e_yr) + " kg"}</b> CO₂e/yr</span><span><b>${fmt.usd(o.usd_yr)}</b>/yr</span><span>one-off ${fmt.usd(o.one_off)}</span>${o.payback_months !== null ? `<span>payback ${o.payback_months} mo</span>` : ""}</div>
      <ul class="pro">${o.pros.map((p) => `<li>${esc(p)}</li>`).join("")}</ul>
      <ul class="con">${o.cons.map((p) => `<li>${esc(p)}</li>`).join("")}</ul>
      ${o.basis ? `<div class="muted" style="margin-top:4px">Basis: ${esc(o.basis)}</div>` : ""}
    </div>`).join("") + "</div>";
}
["aLever", "aOwner", "aStatus"].forEach((id) => $(id).addEventListener("input", renderActions));
function filteredActions() {
  const fl = $("aLever").value, fo = $("aOwner").value, fs = $("aStatus").value;
  return (FLEET.actions || []).filter((x) => (!FIND_FILTER || FIND_FILTER.keys.has(akey(x))) && (!fl || x.lever === fl) && (!fo || x.owner === fo) && (!fs || (STATUS[akey(x)] || "Proposed") === fs));
}
function renderActions() {
  if (!FLEET || !FLEET.actions) return;
  const all = FLEET.actions.filter((x) => (STATUS[akey(x)] || "Proposed") !== "Rejected");
  const sum = (k) => all.reduce((s, x) => s + (x[k] || 0), 0);
  const s2 = all.filter((x) => (x.scope || "").startsWith("Scope 2")).reduce((s, x) => s + x.tco2_yr, 0);
  const s3 = all.filter((x) => (x.scope || "").startsWith("Scope 3")).reduce((s, x) => s + x.tco2_yr, 0);
  const done = FLEET.actions.filter((x) => STATUS[akey(x)] === "Done");
  $("actKpis").innerHTML = [
    kpi("Actions proposed", all.length, `${done.length} done · one-off ${fmt.k(sum("one_off"))}`),
    kpi("Carbon addressable", fmt.n(sum("tco2_yr") * 1000) + " kg CO₂e/yr", `Scope 2: ${fmt.n(s2 * 1000)} kg · Scope 3: ${fmt.n(s3 * 1000)} kg`, "good"),
    kpi("Electricity addressable", fmt.n(sum("kwh_yr")) + " kWh/yr", "monitored devices only"),
    kpi("Value addressable", fmt.k(sum("usd_yr")) + "/yr", "before implementation cost"),
  ].join("");
  const owners = [...new Set(FLEET.actions.map((x) => x.owner))].sort();
  const sel = $("aOwner"), cur = sel.value;
  if (sel.options.length !== owners.length + 1) { sel.innerHTML = `<option value="">All</option>` + owners.map((o) => `<option>${esc(o)}</option>`).join(""); sel.value = cur; }
  const fc = $("findFilter");
  fc.hidden = !FIND_FILTER;
  if (FIND_FILTER) {
    fc.innerHTML = `<b>Showing:</b> ${esc(FIND_FILTER.label)} (${FIND_FILTER.keys.size} devices) <button class="btn ghost small" id="ffClear">Show all devices ✕</button> <button class="btn ghost small" id="ffBack">← Back to groups</button>`;
    $("ffClear").onclick = () => { FIND_FILTER = null; renderActions(); };
    $("ffBack").onclick = () => showTab("options");
  }
  const rows = filteredActions();
  $("actCount").textContent = `${rows.length} of ${FLEET.actions.length} actions`;
  $("actTable").querySelector("tbody").innerHTML = rows.map((x) => {
    const st = STATUS[akey(x)] || "Proposed";
    return `<tr class="st-${st}">
      <td>${x.priority}</td>
      <td class="sys"><b>${esc(x.device)}<span class="src ${x.source === "agent" ? "agent" : ""}">${x.source === "agent" ? "real" : "sim"}</span></b><span>${esc(x.role || x.type)}</span></td>
      <td><span class="chip ${x.lever}">${esc(x.label)}</span><br><span class="small">${esc(x.reason)}</span></td>
      <td class="small"><b>${esc(FIND_FILTER ? chosenOption(akey(x)) : (x.recommended || x.action))}</b> ${FIND_FILTER ? '<span class="tag pk">in package</span>' : ""} ${confPill(x.confidence)}<br><span class="muted">${esc(x.action)}</span></td><td class="small">${esc(x.owner)}</td>
      <td class="num">${x.tco2_yr ? fmt.n(x.tco2_yr * 1000) : "-"}</td><td class="num">${x.usd_yr ? fmt.usd(x.usd_yr) : "-"}</td>
      <td class="num">${x.one_off ? fmt.usd(x.one_off) : "-"}</td><td class="num">${x.payback_months !== null && x.payback_months !== undefined ? x.payback_months + " mo" : "-"}</td>
      <td class="small">${esc(x.verify)}</td>
      <td><select class="status" data-k="${esc(akey(x))}" ${ROLE === "leader" || ROLE === "viewer" ? "disabled title=\"View only\"" : ""}>${STATUSES.map((o) => `<option ${o === st ? "selected" : ""}>${o}</option>`).join("")}</select></td></tr>`;
  }).join("") || `<tr><td colspan="11">No actions match these filters.</td></tr>`;
  $("actTable").querySelectorAll("tbody tr[class^=st-]").forEach((tr, i) => tr.addEventListener("click", (ev) => {
    if (ev.target.tagName === "SELECT" || ev.target.tagName === "OPTION") return;
    openFinding(akey(rows[i]));
  }));
  $("actTable").classList.add("clickrow");
  $("actTable").querySelectorAll("select.status").forEach((s) => s.addEventListener("change", async () => {
    const r = await saveStatus(s.dataset.k, s.value);
    $("actCount").textContent = r.ok ? "Status saved for everyone (logged)." : "Not saved: " + (r.data.error || r.status);
    renderActions();
  }));
}
$("exportCsv").addEventListener("click", () => {
  if (!FLEET) return;
  const cols = ["priority", "device", "type", "source", "label", "reason", "action", "owner", "effort", "scope", "kwh_yr", "usd_yr", "tco2_yr", "verify", "status"];
  const q = (v) => '"' + String(v ?? "").replace(/"/g, '""') + '"';
  const lines = [cols.join(",")].concat(filteredActions().map((x) => cols.map((c) => q(c === "status" ? (STATUS[akey(x)] || "Proposed") : x[c])).join(",")));
  const blob = new Blob([lines.join("\r\n")], { type: "text/csv" });
  const el = document.createElement("a"); el.href = URL.createObjectURL(blob); el.download = "greensight-action-plan.csv"; el.click(); setTimeout(() => URL.revokeObjectURL(el.href), 1000);
});


// ------------------------------------------------------------------ carbon baseline
$("saveBase").addEventListener("click", () => showTab("progress"));
$("exportBase").addEventListener("click", () => {
  if (!FLEET) return;
  const blob = new Blob([JSON.stringify({ exported: new Date().toISOString(), window_s: Number(winSel.value), baseline: FLEET.baseline }, null, 2)], { type: "application/json" });
  const el = document.createElement("a"); el.href = URL.createObjectURL(blob); el.download = "greensight-carbon-baseline.json"; el.click(); setTimeout(() => URL.revokeObjectURL(el.href), 1000);
});
function renderBaseline() {
  if (!FLEET || !FLEET.baseline) return;
  const b = FLEET.baseline, q = b.data_quality;
  $("baseKpis").innerHTML = [
    kpi("IT carbon footprint", fmt.n(b.total_t, 1) + " t CO₂e/yr", `${b.devices} monitored devices`),
    kpi("Scope 2 on-prem electricity", fmt.n(b.scope2_t, 1) + " t", fmt.n(b.kwh_yr / 1000, 1) + " MWh/yr incl. PUE, each device's grid"),
    kpi("Scope 3", fmt.n(b.scope3_t, 1) + " t", `embodied ${fmt.n(b.embodied_t, 1)} t · cloud/colo services ${fmt.n(b.services_t, 1)} t`),
    kpi("Expenses", fmt.k(b.cost_usd) + "/yr", "electricity + cloud/colo bills"),
  ].join("");
  $("baseTable").innerHTML = `<tr><th>Class</th><th class="num">Devices</th><th class="num">MWh/yr</th><th class="num">Scope 2 t</th><th class="num">Scope 3 t</th><th class="num">Total t</th><th class="num">Share</th><th class="num">kg/device</th></tr>` +
    b.by_class.map((r) => `<tr><td>${esc(r.class)}</td><td class="num">${r.devices}</td><td class="num">${fmt.n(r.kwh_yr / 1000, 1)}</td><td class="num">${fmt.n(r.scope2_t, 2)}</td><td class="num" title="services ${r.services_t} t + embodied ${r.embodied_t} t">${fmt.n(r.scope3_t, 2)}</td><td class="num">${fmt.n(r.total_t, 2)}</td><td class="num">${fmt.n(100 * r.total_t / (b.total_t || 1))}%</td><td class="num">${fmt.n(r.kg_per_device)}</td></tr>`).join("") +
    `<tr class="tot"><td>Total</td><td class="num">${b.devices}</td><td class="num">${fmt.n(b.kwh_yr / 1000, 1)}</td><td class="num">${fmt.n(b.scope2_t, 2)}</td><td class="num">${fmt.n(b.scope3_t, 2)}</td><td class="num">${fmt.n(b.total_t, 2)}</td><td class="num">100%</td><td class="num">${fmt.n(b.total_t * 1000 / (b.devices || 1))}</td></tr>`;
  $("baseQuality").textContent = `Data quality: power measured on ${q.power_measured}, modelled on ${q.power_modelled}, missing on ${q.power_missing} devices. Modelled watts are estimates until metered.`;
  if (document.querySelector("#tab-baseline.active")) stackBars($("baseChart"), b.by_class.map((r) => r.class), b.by_class.map((r) => r.scope2_t), b.by_class.map((r) => r.scope3_t));
  const o = b.org_estimate;
  $("orgTable").innerHTML = `<tr><th>Class</th><th class="num">Devices</th><th class="num">MWh/yr</th><th class="num">Scope 2 t</th><th class="num">Scope 3 t</th><th class="num">Total t</th></tr>` +
    o.rows.map((r) => `<tr><td>${esc(r.class)}</td><td class="num">${fmt.n(r.devices)}</td><td class="num">${fmt.n(r.kwh_yr / 1000)}</td><td class="num">${fmt.n(r.scope2_t, 1)}</td><td class="num">${fmt.n(r.scope3_t, 1)}</td><td class="num">${fmt.n(r.total_t, 1)}</td></tr>`).join("") +
    `<tr class="tot"><td>Organisation estimate</td><td class="num">${fmt.n(o.rows.reduce((s, r) => s + r.devices, 0))}</td><td class="num">${fmt.n(o.kwh_yr / 1000)}</td><td class="num">${fmt.n(o.scope2_t, 1)}</td><td class="num">${fmt.n(o.scope3_t, 1)}</td><td class="num">${fmt.n(o.total_t, 1)}</td></tr>`;
  // snapshot comparison
  const BS = baseSnap();
  if (BS) {
    const s = BS, row = (n, a, c, u, d = 1) => { const diff = c - a, pct = a ? 100 * diff / a : 0; return `<tr><td>${n}</td><td class="num">${fmt.n(a, d)} ${u}</td><td class="num">${fmt.n(c, d)} ${u}</td><td class="num" style="color:${diff <= 0 ? "#2E7D5B" : "#B5473A"}">${diff <= 0 ? "" : "+"}${fmt.n(diff, d)} (${fmt.n(pct, 1)}%)</td></tr>`; };
    $("compareTable").innerHTML = `<tr><th>Metric</th><th class="num">Baseline ${new Date(BS.ts * 1000).toLocaleDateString()}</th><th class="num">Now</th><th class="num">Change</th></tr>` +
      row("Total footprint", s.total_t, b.total_t, "t", 2) + row("Scope 2", s.scope2_t, b.scope2_t, "t", 2) + row("Scope 3", s.scope3_t, b.scope3_t, "t", 2) + row("Electricity", s.kwh_yr, b.kwh_yr, "kWh", 0) + row("Cost", s.cost_usd, b.cost_usd, "$", 0);
  } else $("compareTable").innerHTML = `<tr><td class="muted">No baseline snapshot yet: it is taken automatically once data arrives (Progress page).</td></tr>`;
  // target after actions
  const acts = (FLEET.actions || []).filter((x) => (STATUS[akey(x)] || "Proposed") !== "Rejected");
  const cut = Math.min(b.total_t, acts.reduce((s, x) => s + (x.tco2_yr || 0), 0)), keep = b.total_t - cut;
  $("targetBar").innerHTML = `<div class="tgt"><div style="width:${100 * keep / (b.total_t || 1)}%;background:#4F7A9A">${fmt.n(keep, 1)} t remaining</div><div style="width:${100 * cut / (b.total_t || 1)}%;background:#2E7D5B">${fmt.n(cut, 1)} t</div></div>`;
  $("targetNote").textContent = `Carrying out the ${acts.length} proposed or approved actions would cut the monitored baseline from ${fmt.n(b.total_t, 1)} to ${fmt.n(keep, 1)} t CO₂e/yr (−${fmt.n(100 * cut / (b.total_t || 1), 0)}%). Verified only after re-measurement.`;
  const f = b.factors;
  $("baseFactors").innerHTML = `<b>Factors:</b> grid ${f.grid_kg_per_kwh} kg CO₂e/kWh (${esc(f.grid_basis || "EPA eGRID2023")}, see Regions tab) · on-prem PUE ${f.pue} (Uptime Institute 2025), AWS 1.15, Azure 1.12 · price $${f.price}/kWh (EIA 2025) unless a site declares its own. Embodied: ` +
    Object.entries(f.embodied).map(([k, v]) => `${esc(k)} ${v.kg} kg / ${v.life} yrs (${esc(v.basis)})`).join(" · ") + ` · GPU card ${f.gpu_embodied_kg} kg (assumption).`;
}
function stackBars(cv, labels, a, b) {
  const { ctx, w, h } = setupCanvas(cv); const L = 70, R = 50, T = 8, B = 8, n = labels.length || 1;
  const max = Math.max(1e-9, ...a.map((v, i) => v + b[i])), bh = (h - T - B) / n;
  labels.forEach((lab, i) => {
    const y = T + i * bh + bh * 0.18, x0 = L, wa = (w - L - R) * a[i] / max, wb = (w - L - R) * b[i] / max;
    ctx.fillStyle = "#2E7D5B"; ctx.fillRect(x0, y, wa, bh * 0.64);
    ctx.fillStyle = "#D9932B"; ctx.fillRect(x0 + wa, y, wb, bh * 0.64);
    ctx.fillStyle = "#1E2B27"; ctx.textAlign = "right"; ctx.fillText(lab, L - 8, y + bh * 0.4);
    ctx.textAlign = "left"; ctx.fillText(fmt.n(a[i] + b[i], 1) + " t", x0 + wa + wb + 6, y + bh * 0.4);
  });
}

// ------------------------------------------------------------------ AI patterns
function renderPatterns() {
  if (!FLEET) return;
  const P = FLEET.patterns || [];
  if (!P.length) { $("patternCards").innerHTML = `<div class="card muted">Patterns appear once at least three devices in a group have a full day of data.</div>`; return; }
  $("patternCards").innerHTML = P.map((c, i) => {
    const mem = c.members.map((m) => { const d = FLEET.devices.find((x) => x.id === m) || {}; const p = d.pattern || {}; return `<li><b>${esc(m)}</b> · confidence ${p.confidence ?? "-"}${p.unusual ? ' <span class="ptag u">unusual</span>' : ""}</li>`; }).join("");
    const ce = c.centroid;
    return `<div class="card pcard"><h3>${esc(c.label)} <span class="pill">${c.members.length} · ${esc(c.group)}</span></h3>
      <div class="muted small">Centre: day ${ce.day_cpu}% · evening ${ce.evening_cpu}% · night ${ce.night_cpu}% CPU · P95 ${ce.p95_cpu}% · GPU ${ce.gpu}% · asleep ${fmt.n(ce.sleep_share * 100)}% of time</div>
      <canvas id="pc${i}" height="110"></canvas><div class="legend">Mean CPU by hour of day (0-23 h)</div><ul class="small">${mem}</ul></div>`;
  }).join("");
  if (document.querySelector("#tab-patterns.active")) P.forEach((c, i) => hourBars($("pc" + i), c.hourly));
}
function hourBars(cv, vals) {
  const { ctx, w, h } = setupCanvas(cv); const L = 26, B = 14, max = Math.max(20, ...vals.map((v) => v || 0)), bw = (w - L) / 24;
  ctx.fillStyle = "#7A8C85"; ctx.fillText(Math.round(max) + "%", 0, 10); ctx.fillText("0", 12, h - B);
  vals.forEach((v, i) => { const bh = (h - B - 4) * (v || 0) / max; ctx.fillStyle = i < 6 || i >= 20 ? "#4F7A9A" : "#2E7D5B"; ctx.fillRect(L + i * bw + 1, h - B - bh, bw - 2, bh); if (i % 6 === 0) { ctx.fillStyle = "#7A8C85"; ctx.fillText(String(i), L + i * bw, h - 2); } });
}

// ------------------------------------------------------------------ business case model
const BASE = {
  price: 0.1341, factor: 0.3497, pue: 1.54, discount: 7, years: 5, ramp: 50,
  pm_units: 1500, pm_kwh: 240, pm_comp: 75, rollout: 27306,
  srv_units: 7, srv_watts: 300, srv_other: 2000, migration: 20664,
  ext_units: 133, ext_price: 1000, ext_refurb: 150, ext_kg: 81,
  rs_units: 200, rs_saving: 250,
  storage: 2000,
  platform: 45000, meters: 7000, opex: 25400, carbon_price: 0,
  on_power: true, on_srv: true, on_ext: true, on_rs: true, on_sto: true,
};
let M = { ...BASE };
const INPUTS = [
  ["Shared assumptions", null, [["price", "Electricity price ($/kWh)", 0.0001], ["factor", "Grid factor (kg CO₂e/kWh)", 0.0001], ["pue", "Server-room PUE", 0.01], ["discount", "Discount rate (%)", 0.5], ["years", "Horizon (years)", 1], ["ramp", "Year-1 benefit realisation (%)", 5], ["carbon_price", "Carbon price for adjusted ROSI ($/t CO₂e)", 1]]],
  ["1 Power management", "on_power", [["pm_units", "Desktops without verified sleep", 10], ["pm_kwh", "kWh saved per desktop/yr", 10], ["pm_comp", "Compliance (%)", 5], ["rollout", "Rollout cost ($)", 100]]],
  ["2 Server consolidation", "on_srv", [["srv_units", "Servers retired or virtualised", 1], ["srv_watts", "Average watts per server", 10], ["srv_other", "Licence + maintenance $/server/yr", 100], ["migration", "Migration cost ($)", 500]]],
  ["3 Life extension", "on_ext", [["ext_units", "Devices kept 1 extra year /yr", 5], ["ext_price", "New device price ($)", 50], ["ext_refurb", "Refurbishment per device ($)", 10], ["ext_kg", "Manufacturing kg CO₂e per device", 1]]],
  ["4 Right-sizing", "on_rs", [["rs_units", "Right-sized purchases /yr", 5], ["rs_saving", "Saving per purchase ($)", 10]]],
  ["5 Storage", "on_sto", [["storage", "Deferred storage expansion ($/yr)", 100]]],
  ["Platform costs", null, [["platform", "GreenSight build ($)", 500], ["meters", "Validation meters ($)", 500], ["opex", "Annual operating cost ($)", 500]]],
];
function buildInputs() {
  $("modelInputs").innerHTML = INPUTS.map(([title, flag, fields]) => `
    <h4>${title}${flag ? `<span class="elig"><input type="checkbox" data-flag="${flag}" ${M[flag] ? "checked" : ""}> passes service tests</span>` : ""}</h4>
    ${fields.map(([k, label, step]) => `<label>${label}<input type="number" data-k="${k}" step="${step}" value="${M[k]}"></label>`).join("")}`).join("");
  $("modelInputs").querySelectorAll("input[type=number]").forEach((i) => i.addEventListener("input", () => { const v = parseFloat(i.value); if (Number.isFinite(v)) { M[i.dataset.k] = v; renderBusiness(); } }));
  $("modelInputs").querySelectorAll("input[type=checkbox]").forEach((i) => i.addEventListener("change", () => { M[i.dataset.flag] = i.checked; renderBusiness(); }));
}
function model(m, scale = 1) {
  const pmK = m.pm_units * m.pm_kwh * m.pm_comp / 100, srvK = m.srv_units * m.srv_watts * 8.76 * m.pue;
  const levers = [
    { name: "Power management", on: m.on_power, kwh: pmK, usd: pmK * m.price, t: pmK * m.factor / 1000, cost: m.rollout },
    { name: "Server consolidation", on: m.on_srv, kwh: srvK, usd: srvK * m.price + m.srv_units * m.srv_other, t: srvK * m.factor / 1000, cost: m.migration },
    { name: "Life extension", on: m.on_ext, kwh: 0, usd: m.ext_units * (m.ext_price - m.ext_refurb), t: m.ext_units * m.ext_kg / 1000, cost: 0 },
    { name: "Right-sizing", on: m.on_rs, kwh: 0, usd: m.rs_units * m.rs_saving, t: 0, cost: 0 },
    { name: "Storage deferral", on: m.on_sto, kwh: 0, usd: m.storage, t: 0, cost: 0 },
  ];
  const act = levers.filter((l) => l.on);
  const gross = act.reduce((a, l) => a + l.usd, 0) * scale;
  const init = m.platform + m.meters + act.reduce((a, l) => a + l.cost, 0);
  const r = m.discount / 100, N = Math.max(1, Math.round(m.years));
  const cf = [-init]; for (let y = 1; y <= N; y++) cf.push(gross * (y === 1 ? m.ramp / 100 : 1) - m.opex);
  const npv = cf.reduce((a, c, t) => a + c / (1 + r) ** t, 0);
  let cum = cf[0], pb = null; for (let t = 1; t < cf.length; t++) { if (cum + cf[t] >= 0 && cf[t] > 0) { pb = t - 1 + (-cum) / cf[t]; break; } cum += cf[t]; }
  let pvc = init, pvb = 0; for (let y = 1; y <= N; y++) { pvc += m.opex / (1 + r) ** y; pvb += gross * (y === 1 ? m.ramp / 100 : 1) / (1 + r) ** y; }
  const cumul = []; cf.reduce((a, c) => { cumul.push(a + c); return a + c; }, 0);
  const t = act.reduce((a, l) => a + l.t, 0) * scale;
  // sustainability-adjusted ROSI: avoided tonnes valued at a carbon price (same ramp and discounting); cash NPV/payback unchanged
  const cprice = m.carbon_price || 0;
  let pvt = 0; for (let y = 1; y <= N; y++) pvt += t * (y === 1 ? m.ramp / 100 : 1) / (1 + r) ** y;
  const pvcv = pvt * cprice;
  return { levers, gross, init, cf, cumul, npv, pb, rosi: (pvb - pvc) / pvc, kwh: act.reduce((a, l) => a + l.kwh, 0) * scale, t,
    pvb, pvc, pvt, cprice, carbon_yr: t * cprice, pvcv, npv_adj: npv + pvcv, rosi_adj: (pvb + pvcv - pvc) / pvc };
}
// ---- Monte Carlo (identical ranges, order and seeded generator to montecarlo.py)
const MC_RANGES = [["pm_units", 0.67, 1.22, "Desktops without verified sleep"], ["pm_kwh", 0.75, 1.10, "kWh saved per desktop"], ["pm_comp", 0.73, 1.20, "Sleep-policy compliance"],
  ["srv_units", 0.60, 1.40, "Servers retired or virtualised"], ["srv_watts", 0.67, 1.50, "Average watts per server"], ["srv_other", 0.50, 1.50, "Licence + maintenance per server"],
  ["ext_units", 0.50, 1.50, "Devices kept one extra year"], ["ext_price", 0.80, 1.30, "New device price"], ["ext_refurb", 0.67, 1.67, "Refurbishment per device"],
  ["ext_kg", 0.75, 1.35, "Manufacturing kg CO₂e per device"], ["rs_units", 0.50, 1.33, "Right-sized purchases"], ["rs_saving", 0.60, 1.40, "Saving per right-sized purchase"],
  ["storage", 0.50, 1.33, "Deferred storage expansion"], ["price", 0.90, 1.20, "Electricity price"], ["factor", 0.72, 1.20, "Grid emission factor"], ["pue", 0.85, 1.10, "Server-room PUE"],
  ["ramp", 0.60, 1.40, "Year-1 benefit realisation"], ["platform", 0.90, 1.35, "GreenSight build cost"], ["migration", 0.85, 1.35, "Server migration cost"],
  ["rollout", 0.85, 1.35, "Power-policy rollout cost"], ["meters", 0.90, 1.20, "Validation meters"], ["opex", 0.85, 1.35, "Annual operating cost"]];
function mulberry32(a) { return function () { a |= 0; a = a + 0x6D2B79F5 | 0; let t = Math.imul(a ^ a >>> 15, 1 | a); t = t + Math.imul(t ^ t >>> 7, 61 | t) ^ t; return ((t ^ t >>> 14) >>> 0) / 4294967296; }; }
function tri(u, lo, mode, hi) { if (hi <= lo) return mode; const c = (mode - lo) / (hi - lo); return u < c ? lo + Math.sqrt(u * (hi - lo) * (mode - lo)) : hi - Math.sqrt((1 - u) * (hi - lo) * (hi - mode)); }
function pctl(xs, q) { const s = [...xs].sort((a, b) => a - b), k = (s.length - 1) * q, f = Math.floor(k); return s[f] + (s[Math.min(f + 1, s.length - 1)] - s[f]) * (k - f); }
let MC_CACHE = { key: null, res: null };
function monteCarlo(m, n = 5000, seed = 20261129) {
  const key = JSON.stringify(m);
  if (MC_CACHE.key === key) return MC_CACHE.res;
  const rnd = mulberry32(seed), o = { npv: [], pb: [], rosi: [], t: [] };
  for (let i = 0; i < n; i++) {
    const x = { ...m };
    MC_RANGES.forEach(([k, lo, hi]) => { x[k] = tri(rnd(), m[k] * lo, m[k], m[k] * hi); });
    const r = model(x); o.npv.push(r.npv); o.pb.push(r.pb ?? 99); o.rosi.push(r.rosi); o.t.push(r.t);
  }
  const res = { n, s: {} };
  Object.entries(o).forEach(([k, v]) => { res.s[k] = { p10: pctl(v, 0.1), p50: pctl(v, 0.5), p90: pctl(v, 0.9) }; });
  res.pos = o.npv.filter((v) => v > 0).length / n; res.pb3 = o.pb.filter((v) => v <= 3).length / n; res.min = Math.min(...o.npv);
  res.tornado = MC_RANGES.map(([k, lo, hi, label]) => { const a = model({ ...m, [k]: m[k] * lo }).npv, b = model({ ...m, [k]: m[k] * hi }).npv; return { label, a, b, swing: Math.abs(b - a) }; })
    .sort((p, q) => q.swing - p.swing).slice(0, 8);
  MC_CACHE = { key, res };
  return res;
}
function renderMonteCarlo() {
  const R = monteCarlo(M), S = R.s, base = model(M).npv;
  $("mcTable").innerHTML = `<tr><th>Result</th><th class="num">P10</th><th class="num">P50</th><th class="num">P90</th></tr>` +
    `<tr><td>NPV (5 yrs, 7%)</td><td class="num">${fmt.k(S.npv.p10)}</td><td class="num"><b>${fmt.k(S.npv.p50)}</b></td><td class="num">${fmt.k(S.npv.p90)}</td></tr>` +
    `<tr><td>Payback (years)</td><td class="num">${S.pb.p10.toFixed(2)}</td><td class="num"><b>${S.pb.p50.toFixed(2)}</b></td><td class="num">${S.pb.p90.toFixed(2)}</td></tr>` +
    `<tr><td>ROSI</td><td class="num">${fmt.n(S.rosi.p10 * 100)}%</td><td class="num"><b>${fmt.n(S.rosi.p50 * 100)}%</b></td><td class="num">${fmt.n(S.rosi.p90 * 100)}%</td></tr>` +
    `<tr><td>t CO₂e avoided / yr</td><td class="num">${fmt.n(S.t.p10, 1)}</td><td class="num"><b>${fmt.n(S.t.p50, 1)}</b></td><td class="num">${fmt.n(S.t.p90, 1)}</td></tr>`;
  $("mcNote").innerHTML = `<b>${(R.pos * 100).toFixed(1)}%</b> of runs have NPV &gt; 0 (lowest ${fmt.k(R.min)}); <b>${(R.pb3 * 100).toFixed(1)}%</b> pay back within 3 years. The median sits below the base case because costs are skewed upward.`;
  const lo = Math.min(...R.tornado.map((t) => Math.min(t.a, t.b))), hi = Math.max(...R.tornado.map((t) => Math.max(t.a, t.b))), span = hi - lo || 1, X = (v) => (100 * (v - lo) / span);
  $("tornado").innerHTML = `<div class="tor">` + R.tornado.map((t) => {
    const a = Math.min(t.a, t.b), b = Math.max(t.a, t.b);
    return `<div>${esc(t.label)}</div><div class="bar"><div style="left:${X(a)}%;width:${X(base) - X(a)}%;background:#D9A39A"></div><div style="left:${X(base)}%;width:${X(b) - X(base)}%;background:#8FC1A6"></div><i class="mid" style="left:${X(base)}%"></i><span style="left:0">${fmt.k(a)}</span><span style="right:0">${fmt.k(b)}</span></div>`;
  }).join("") + `</div>`;
}
function breakEvenShare(m) { let lo = 0, hi = 3; for (let i = 0; i < 60; i++) { const mid = (lo + hi) / 2; if (model(m, mid).npv > 0) hi = mid; else lo = mid; } return hi; }
function renderBusiness() {
  if (!$("modelInputs").innerHTML) buildInputs();
  const R = model(M);
  $("bizKpis").innerHTML = [
    kpi("Initial investment", fmt.k(R.init), "platform + active lever costs"),
    kpi("Gross value / yr", fmt.k(R.gross), `${fmt.n(R.kwh / 1000, 0)} MWh · ${fmt.n(R.t, 1)} t CO₂e`),
    kpi("Simple payback", R.pb !== null ? R.pb.toFixed(2) + " yrs" : "beyond horizon", "from project start", R.pb !== null && R.pb < 3 ? "good" : "warn"),
    kpi(`NPV (${M.years} yrs, ${M.discount}%)`, fmt.k(R.npv), "after operating costs", R.npv >= 0 ? "good" : "bad"),
    kpi("ROSI (PV basis)", fmt.n(R.rosi * 100) + "%", "(PV benefits − PV costs) / PV costs", R.rosi >= 0 ? "good" : "bad"),
    kpi("Sustainability-adjusted ROSI", fmt.n(R.rosi_adj * 100) + "%", R.cprice ? `CO₂e at $${fmt.n(R.cprice)}/t adds ${fmt.k(R.pvcv)} PV` : "set a carbon price to monetise CO₂e", R.rosi_adj >= 0 ? "good" : "bad"),
  ].join("");
  $("leverTable").innerHTML = `<tr><th>Lever</th><th class="num">kWh/yr</th><th class="num">Value/yr</th><th class="num">t CO₂e/yr</th><th class="num">One-off cost</th></tr>` +
    R.levers.map((l) => `<tr class="${l.on ? "" : "off"}"><td>${l.name}${l.on ? "" : " (fails service test)"}</td><td class="num">${fmt.n(l.kwh)}</td><td class="num">${fmt.usd(l.usd)}</td><td class="num">${fmt.n(l.t, 1)}</td><td class="num">${l.cost ? fmt.usd(l.cost) : "-"}</td></tr>`).join("") +
    `<tr class="tot"><td>Total (active levers)</td><td class="num">${fmt.n(R.kwh)}</td><td class="num">${fmt.usd(R.gross)}</td><td class="num">${fmt.n(R.t, 1)}</td><td class="num">${fmt.usd(R.init - M.platform - M.meters)}</td></tr>`;
  if (document.querySelector("#tab-business.active")) barChart($("cashChart"), R.cumul.map((_, i) => i ? "Y" + i : "Start"), R.cumul);
  $("scenTable").innerHTML = `<tr><th>Scenario</th><th class="num">Gross/yr</th><th class="num">NPV</th><th class="num">Payback</th></tr>` +
    [["Low (50%)", 0.5], ["Base", 1], ["High (125%)", 1.25]].map(([n, s]) => { const x = model(M, s); return `<tr><td>${n}</td><td class="num">${fmt.k(x.gross)}</td><td class="num">${fmt.k(x.npv)}</td><td class="num">${x.pb !== null ? x.pb.toFixed(2) + " yrs" : "beyond"}</td></tr>`; }).join("");
  $("carbonTable").innerHTML = `<tr><th>Carbon price</th><th class="num">CO₂e value/yr</th><th class="num">Adjusted NPV</th><th class="num">Adjusted ROSI</th></tr>` +
    [["Not monetised ($0)", 0], ["EPA/IWG interim, 3% ($51/t)", 51], ["EPA 2023, 2% ($190/t)", 190]].concat(M.carbon_price && ![0, 51, 190].includes(M.carbon_price) ? [["Your input ($" + M.carbon_price + "/t)", M.carbon_price]] : [])
      .map(([n, p]) => { const x = model({ ...M, carbon_price: p }); return `<tr><td>${n}</td><td class="num">${fmt.usd(x.carbon_yr)}</td><td class="num">${fmt.k(x.npv_adj)}</td><td class="num">${fmt.n(x.rosi_adj * 100)}%</td></tr>`; }).join("");
  renderMonteCarlo();
  const be = breakEvenShare(M);
  $("breakeven").textContent = `Break-even: NPV reaches zero at ${fmt.n(be * 100)}% of base benefits (${fmt.k(R.gross * be)}/yr).`;
}
$("resetModel").addEventListener("click", () => { M = { ...BASE }; $("modelInputs").innerHTML = ""; $("calNote").hidden = true; renderBusiness(); });
$("calibrate").addEventListener("click", () => {
  if (!FLEET) return;
  const L = FLEET.levers, R = FLEET.rates, notes = [];
  if (R.desktops) { M.pm_units = Math.round(3000 * L.power.count / R.desktops); notes.push(`${L.power.count}/${R.desktops} desktops never slept → ${M.pm_units} of 3,000`); }
  if (R.servers) { M.srv_units = Math.round(80 * L.consolidate.count / R.servers); notes.push(`${L.consolidate.count}/${R.servers} servers lightly used → ${M.srv_units} of 80`); }
  if (R.due) { M.ext_units = Math.round(1250 * L.extend.count / R.due); notes.push(`${L.extend.count}/${R.due} due devices pass tests → ${M.ext_units} of 1,250 refreshes`); }
  if (R.endpoints) { M.rs_units = Math.round(1250 * L.rightsize.count / R.endpoints); notes.push(`${L.rightsize.count}/${R.endpoints} endpoints over-specified → ${M.rs_units} of 1,250 purchases`); }
  $("calNote").hidden = false;
  $("calNote").innerHTML = "<b>Calibrated from telemetry shares:</b> " + esc(notes.join("; ")) + ". A small monitored sample is not representative of the organisation; treat this as a what-if, not a forecast.";
  $("modelInputs").innerHTML = ""; renderBusiness();
});

// ------------------------------------------------------------------ data review
$("candSearch").addEventListener("input", renderCandidates);
function renderData() {
  const scanned = FILES.reduce((a, f) => a + f.scanned_bytes, 0), cand = FILES.reduce((a, f) => a + f.candidate_bytes, 0);
  $("dataKpis").innerHTML = [kpi("Folders reporting", FILES.length, "approved folders only"), kpi("Data scanned", fmt.bytes(scanned), FILES.reduce((a, f) => a + f.scanned_files, 0).toLocaleString() + " files"),
    kpi("Dark data (not used 90+ days)", fmt.bytes(cand), (scanned ? (100 * cand / scanned).toFixed(1) : 0) + "% of scanned data", "warn"),
    kpi("Automatic deletions", "0", "owners decide; by design")].join("");
  const ages = {}, types = {};
  FILES.forEach((f) => { (f.age_buckets || []).forEach((b) => { ages[b.label] = (ages[b.label] || 0) + b.bytes; }); (f.categories || []).forEach((c) => { types[c.extension] = (types[c.extension] || 0) + c.bytes; }); });
  const bars = (obj, order) => { const keys = order || Object.keys(obj).sort((a, b) => obj[b] - obj[a]).slice(0, 8); const mx = Math.max(1, ...keys.map((k) => obj[k] || 0));
    return keys.map((k) => `<tr><td>${esc(k)}</td><td class="barcell"><span class="bar" style="width:${(100 * (obj[k] || 0) / mx).toFixed(0)}%"></span></td><td class="num">${fmt.bytes(obj[k] || 0)}</td></tr>`).join("") || `<tr><td class="muted">No data yet</td></tr>`; };
  $("darkAges").innerHTML = bars(ages, ["Used in last 90 days", "90 days to 1 year", "1 to 3 years", "Over 3 years"]);
  $("darkTypes").innerHTML = bars(types);
  $("auditTable").innerHTML = `<tr><th>Device</th><th class="num">Scanned</th><th class="num">Candidates</th><th class="num">Share</th></tr>` +
    FILES.map((f) => `<tr class="click" data-d="${esc(f.device)}"><td>${esc(f.device)}</td><td class="num">${fmt.bytes(f.scanned_bytes)}</td><td class="num">${fmt.bytes(f.candidate_bytes)}</td><td class="num">${f.scanned_bytes ? (100 * f.candidate_bytes / f.scanned_bytes).toFixed(0) : 0}%</td></tr>`).join("");
  $("auditTable").querySelectorAll("tr.click").forEach((tr) => tr.addEventListener("click", () => { CAND_DEVICE = tr.dataset.d; renderCandidates(); }));
  if (!CAND_DEVICE && FILES.length) CAND_DEVICE = FILES[0].device;
  renderCandidates();
}
function renderCandidates() {
  const f = FILES.find((x) => x.device === CAND_DEVICE), q = $("candSearch").value.toLowerCase();
  $("candTitle").textContent = f ? `Candidate files - ${f.device}` : "Candidate files";
  const list = f ? (f.candidates || []).filter((c) => !q || c.name.toLowerCase().includes(q)) : [];
  const idle = (c) => { const t = Math.max(c.last_accessed || 0, c.last_modified || 0); return t ? Math.floor((Date.now() / 1000 - t) / 86400) : null; };
  $("candTable").innerHTML = `<tr><th>File (relative)</th><th class="num">Size</th><th>Last opened</th><th>Last changed</th><th class="num">Unused for</th></tr>` +
    (list.map((c) => `<tr><td title="${esc(c.reason)}">${esc(c.name)}</td><td class="num">${fmt.bytes(c.bytes)}</td><td>${c.last_accessed ? new Date(c.last_accessed * 1000).toLocaleDateString() : "-"}</td><td>${c.last_modified ? new Date(c.last_modified * 1000).toLocaleDateString() : "-"}</td><td class="num">${idle(c) !== null ? idle(c).toLocaleString() + " days" : "-"}</td></tr>`).join("")
      || `<tr><td colspan="5" class="muted">${f ? "File names were not shared for this folder (names are opt-in)." : "No folder audits yet."}</td></tr>`);
}

// ------------------------------------------------------------------ export
// ------------------------------------------------------------------ exceptions and event log
["eSev", "eCat", "eSearch"].forEach((id) => $(id).addEventListener("input", renderExceptions));
const SEV_RANK = { critical: 0, high: 1, warn: 2, info: 3 };
const CAT_LABEL = { offline: "Stopped reporting", capacity: "Resource pressure", cloud_waste: "Idle cloud spend", comatose: "Server doing nothing",
  dirty_grid_idle: "Idle on coal/gas grid", unsupported: "Out of support", gpu_idle: "Idle GPU", telemetry_gap: "Missing data",
  battery: "Weak battery", unusual_pattern: "Unusual pattern", dark_data: "Dark data", sensitive: "Sensitive device" };
const catName = (k) => CAT_LABEL[k] || k;
function renderExceptions() {
  if (!FLEET) return;
  const E = FLEET.exceptions || [], c = FLEET.exception_counts || {};
  const n = (c.critical || 0) + (c.high || 0);
  ["excBadge", "secBadge"].forEach((id) => { const b = $(id); b.hidden = !n; b.textContent = n || ""; b.title = `${c.critical || 0} critical · ${c.high || 0} high`; });
  $("excKpis").innerHTML = [kpi("Critical", c.critical || 0, "service host silent or saturated", c.critical ? "bad" : "good"), kpi("High", c.high || 0, "waste, risk or pressure", c.high ? "warn" : "good"),
    kpi("Warnings", c.warn || 0, "gaps, idle GPUs, batteries"), kpi("Open events", EVENTS.filter((e) => !e.resolved).length, EVENTS.filter((e) => !e.resolved && !e.ack_ts).length + " not acknowledged")].join("");
  const cats = [...new Set(E.map((e) => e.category))].sort(), sel = $("eCat"), cur = sel.value;
  if (sel.options.length !== cats.length + 1) { sel.innerHTML = `<option value="">All</option>` + cats.map((x) => `<option value="${esc(x)}">${esc(catName(x))}</option>`).join(""); sel.value = cur; }
  const fs = $("eSev").value, fc = $("eCat").value, q = $("eSearch").value.toLowerCase();
  const rows = E.filter((e) => (!fs || SEV_RANK[e.severity] <= SEV_RANK[fs]) && (!fc || e.category === fc) && (!q || [e.device, e.site, e.region, e.text].join(" ").toLowerCase().includes(q)));
  $("excCount").textContent = `${rows.length} of ${E.length}`;
  $("excTable").querySelector("tbody").innerHTML = rows.map((e) => `<tr class="click" data-id="${esc(e.device)}"><td>${sev(e.severity)}</td><td>${esc(catName(e.category))}</td>
    <td class="sys"><b>${esc(e.device)}</b><span>${esc(e.role || e.type)}</span></td><td class="small">${esc(e.region || "-")}<br><span class="muted">${esc(e.site || "")}${e.hosting_location && e.hosting_location !== "On site" ? " · hosted at " + esc(e.hosting_location) : ""}</span></td>
    <td>${glabel(e.grid_label)} <span class="small muted">${esc(e.grid || "")}</span></td><td>${esc(e.text)}</td></tr>`).join("") || `<tr><td colspan="6">No exceptions match.</td></tr>`;
  $("excTable").querySelectorAll("tbody tr[data-id]").forEach((tr) => tr.addEventListener("click", () => openDevice(tr.dataset.id)));
}
const ACK_SEL = new Set();
function renderEvents() {
  const open = EVENTS.filter((e) => !e.resolved).length;
  $("evCount").textContent = `${open} open · ${EVENTS.length} shown`;
  const t = (x) => x ? new Date(x * 1000).toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit", second: "2-digit" }) : "-";
  $("evTable").querySelector("tbody").innerHTML = EVENTS.map((e) => {
    let n = ""; try { n = e.notified ? Object.entries(JSON.parse(e.notified)).map(([k, v]) => `${k}: ${v.startsWith("ok") ? "sent" : "failed"}`).join(", ") : ""; } catch (x) { n = ""; }
    return `<tr class="${e.resolved ? "resolved" : ""}"><td>${e.resolved || e.ack_ts ? "" : `<input type="checkbox" class="evsel" data-id="${e.id}" ${ACK_SEL.has(e.id) ? "checked" : ""}>`}</td><td>${e.id}</td><td>${sev(e.severity)}</td>
      <td class="sys"><b>${esc(e.device)}</b><span>${esc(e.site || "")}</span></td><td class="small">${esc(e.text)}</td><td class="small">${t(e.opened)}</td><td class="small">${t(e.last_seen)}</td>
      <td class="small">${e.resolved ? "Resolved " + t(e.resolved) : e.ack_ts ? "Acknowledged by " + esc(e.ack_by) : "<b>Open</b>"}</td><td class="small">${esc(n) || "-"}</td></tr>`;
  }).join("") || `<tr><td colspan="9" class="muted">No events yet. The server evaluates exceptions every 30 s.</td></tr>`;
  $("evTable").querySelectorAll(".evsel").forEach((c) => c.addEventListener("change", () => { const id = Number(c.dataset.id); c.checked ? ACK_SEL.add(id) : ACK_SEL.delete(id); }));
}
$("evAll").addEventListener("change", () => poll(true));
$("evSelAll").addEventListener("change", (e) => { EVENTS.filter((x) => !x.resolved && !x.ack_ts).forEach((x) => e.target.checked ? ACK_SEL.add(x.id) : ACK_SEL.delete(x.id)); renderEvents(); });
$("evAck").addEventListener("click", async () => {
  if (!ACK_SEL.size) { $("evNote").textContent = "Tick events to acknowledge first."; return; }
  const r = await adminCall("/api/events/ack", { ids: [...ACK_SEL], by: "dashboard admin" });
  $("evNote").textContent = r.ok ? `Acknowledged ${ACK_SEL.size} event(s).` : (r.data.error || "Failed") + " (enter the admin token in Admin › Notifications)";
  if (r.ok) { ACK_SEL.clear(); poll(true); }
});

// ------------------------------------------------------------------ regions and grid
function renderRegions() {
  if (!FLEET) return;
  const R = FLEET.regions || [], cg = FLEET.cleanest_grid || {};
  // by the grid each system actually draws from (offices, colocation and cloud host regions)
  const dirty = FLEET.devices.filter((d) => (d.location || {}).label === "Coal/gas-heavy").reduce((s, d) => s + ((d.footprint || {}).kg_co2e_yr || 0), 0),
    all = FLEET.devices.reduce((s, d) => s + ((d.footprint || {}).kg_co2e_yr || 0), 0) || 1;
  $("regKpis").innerHTML = [kpi("Regions · sites", `${R.length} · ${R.reduce((s, r) => s + r.sites.length, 0)}`, `${FLEET.totals.systems} systems`),
    kpi("Carbon on coal/gas-heavy grids", fmt.n(100 * dirty / all) + "%", fmt.n(dirty / 1000, 2) + " t CO₂e/yr", dirty ? "warn" : "good"),
    kpi("Cleanest server site grid", esc(cg.grid || "-"), `${cg.kg_per_kwh ?? "-"} kg CO₂e/kWh · ${cg.label || ""}`, "good"),
    kpi("Clean-grid shift potential", fmt.n(R.reduce((s, r) => s + r.shift_kg_yr, 0)) + " kg/yr", "movable server load, illustrative")].join("");
  $("regTable").innerHTML = `<thead><tr><th>Region (your offices)</th><th>Office grid</th><th>Mix</th><th class="num">kg/kWh</th><th class="num">Systems</th><th class="num">MWh/yr</th><th class="num">t CO₂e/yr</th><th class="num">of which external t</th><th class="num">Cost $/yr</th><th class="num">Savings $/yr</th><th class="num">Shift kg/yr</th><th>Critical / high</th></tr></thead><tbody>` +
    R.map((r) => `<tr class="click" data-r="${esc(r.region)}"><td class="sys"><b>${esc(r.region)}</b><span>${r.sites.map((x) => esc(x.site)).join(", ")}</span></td>
      <td>${esc(r.grid)} ${glabel(r.label)}<br><span class="small muted">clean ${r.clean_pct}% · coal ${r.coal_pct}%</span></td><td>${mixbar(r.mix)}</td>
      <td class="num">${r.kg_per_kwh}</td><td class="num">${r.devices}${r.external ? `<br><span class="small muted">${r.external} external</span>` : ""}</td>
      <td class="num">${fmt.n(r.kwh_yr / 1000, 1)}</td><td class="num"><b>${fmt.n(r.kg_co2e_yr / 1000, 2)}</b></td>
      <td class="num">${r.external ? fmt.n(r.external_kg_yr / 1000, 2) + `<br><span class="small muted">${esc((r.external_grids || []).join(", "))}</span>` : "-"}</td>
      <td class="num">${fmt.usd(r.cost_usd_yr)}</td>
      <td class="num">${fmt.usd(r.save_usd_yr)}<br><span class="small muted">${fmt.n(r.save_kg_yr)} kg</span></td><td class="num">${fmt.n(r.shift_kg_yr)}</td>
      <td>${r.critical ? sev("critical") + " " + r.critical : ""} ${r.high ? sev("high") + " " + r.high : ""}</td></tr>`).join("") + "</tbody>";
  $("regTable").querySelectorAll("tr[data-r]").forEach((tr) => tr.addEventListener("click", () => { fillRegions([...new Set([...(FLEET.all_regions || []), tr.dataset.r])]); regSel.value = tr.dataset.r; savePrefs(); poll(true); }));
  const sites = R.flatMap((r) => r.sites.map((x) => ({ ...x, region: r.region })));
  $("siteTable").innerHTML = `<tr><th>Site (office)</th><th>Office grid</th><th class="num">Systems</th><th>External servers owned</th><th class="num">kWh/yr</th><th class="num">kg CO₂e/yr</th><th class="num">Cost $/yr</th></tr>` +
    sites.map((x) => `<tr><td><b>${esc(x.site)}</b><br><span class="small muted">${esc(x.region)}</span></td><td>${x.grid ? esc(x.grid) + " " + glabel(x.label) : "-"}</td><td class="num">${x.devices}</td>
      <td class="small">${x.external ? `${x.external} (${fmt.n(x.external_kg_yr)} kg)<br><span class="muted">${esc(x.hosted_at.join(", "))}</span>` : "-"}</td><td class="num">${fmt.n(x.kwh_yr)}</td><td class="num">${fmt.n(x.kg_co2e_yr)}</td><td class="num">${fmt.usd(x.cost_usd_yr)}</td></tr>`).join("");
  $("gridTable").innerHTML = `<tr><th>eGRID</th><th class="num">kg/kWh</th><th>Label</th><th>Generation mix</th><th class="num">Clean %</th><th class="num">Coal %</th></tr>` +
    (FLEET.grids || []).map((g) => `<tr><td><b>${esc(g.grid)}</b><br><span class="small muted">${esc(g.grid_name)}</span></td><td class="num">${g.kg_per_kwh}</td><td>${glabel(g.label)}</td><td>${mixbar(g.mix)}</td><td class="num">${g.clean_pct}</td><td class="num">${g.coal_pct}</td></tr>`).join("");
  $("mixLegend").innerHTML = Object.entries(MIX_COLORS).map(([k, v]) => `<span><span class="sw" style="background:${v}"></span>${esc(k)}</span>`).join("") + "<span>Source: EPA eGRID2023 (rev. 2, 2025). Clean = nuclear + hydro + wind + solar + geothermal.</span>";
}
function regionBars(cv, R) {
  const { ctx, w, h } = setupCanvas(cv); const L = 130, Rr = 120, T = 6, n = Math.max(1, R.length), bh = (h - T * 2) / n;
  const max = Math.max(1, ...R.map((r) => r.kg_co2e_yr));
  if (!R.length) { ctx.fillStyle = "#7A8C85"; ctx.fillText("Waiting for data...", 10, h / 2); return; }
  R.forEach((r, i) => {
    const y = T + i * bh + bh * 0.15, bw = (w - L - Rr) * r.kg_co2e_yr / max;
    ctx.fillStyle = GRID_COLORS[r.label] || "#7A8C85"; ctx.fillRect(L, y, bw, bh * 0.7);
    ctx.fillStyle = "#1E2B27"; ctx.textAlign = "right"; ctx.fillText(r.region.slice(0, 20), L - 8, y + bh * 0.45);
    ctx.textAlign = "left"; ctx.fillText(fmt.n(r.kg_co2e_yr / 1000, 2) + " t · " + r.grid, L + bw + 6, y + bh * 0.45);
  });
}

// ------------------------------------------------------------------ external servers
function renderExternal() {
  if (!FLEET || !FLEET.external) return;
  const X = FLEET.external, T = X.totals;
  $("extKpis").innerHTML = [kpi("External servers", T.count, `${T.cloud} cloud VMs · ${T.colo} colocation`), kpi("Bills", fmt.k(T.bill_usd_yr) + "/yr", "declared monthly cost × 12"),
    kpi("Energy · carbon", `${fmt.n(T.facility_kwh_yr / 1000, 1)} MWh`, `${fmt.n(T.kg_co2e_yr)} kg CO₂e / yr incl. provider PUE`),
    kpi("Savings found", fmt.k(T.save_usd_yr) + "/yr", `${fmt.n(T.save_kg_yr)} kg CO₂e/yr`, "good")].join("");
  $("extTable").innerHTML = `<thead><tr><th>Server</th><th>Owned by (site · region)</th><th>Hosted at</th><th>Grid</th><th class="num">vCPU</th><th class="num">CPU P95</th><th class="num">Avg W</th><th class="num">PUE</th><th class="num">kWh/yr</th><th class="num">kg CO₂e/yr</th><th class="num">Bill $/mo</th><th class="num">$/kWh</th><th>Finding &rarr; recommended option</th><th class="num">Save $/yr</th></tr></thead><tbody>` +
    X.rows.map((r) => `<tr class="click" data-id="${esc(r.device)}"><td class="sys"><b>${esc(r.device)}</b><span>${esc(r.role || "")}</span></td>
      <td class="small">${esc(r.site || "-")}<br><span class="muted">${esc(r.region || "")}</span></td>
      <td class="small">${esc(r.hosting_location || "-")}<br><span class="muted">${esc(r.hosting)}${r.hosting === "cloud" ? " · " + esc(r.provider) + " " + esc(r.cloud_region || "") : ""}</span></td><td>${esc(r.grid)} ${glabel(r.grid_label)}<br><span class="small muted">${r.kg_per_kwh} kg/kWh</span></td>
      <td class="num">${r.vcpu ?? "-"}</td><td class="num">${fmt.pct(r.cpu_p95)}</td><td class="num" title="${esc(r.power_basis || "")}">${fmt.n(r.avg_watts, 1)}</td><td class="num">${r.pue}</td>
      <td class="num">${fmt.n(r.facility_kwh_yr)}</td><td class="num">${fmt.n(r.kg_co2e_yr)}</td><td class="num">${r.monthly_cost_usd ? fmt.usd(r.monthly_cost_usd) : "-"}</td>
      <td class="num">${r.usd_per_kwh ?? "-"}</td><td class="small"><b>${esc(r.finding)}</b>${r.recommended ? "<br>&rarr; " + esc(r.recommended) : ""}</td><td class="num">${r.save_usd_yr ? fmt.usd(r.save_usd_yr) : "-"}</td></tr>`).join("") + "</tbody>";
  $("extTable").querySelectorAll("tr[data-id]").forEach((tr) => tr.addEventListener("click", () => openDevice(tr.dataset.id)));
  $("hostTable").innerHTML = `<tr><th>Hosting location</th><th>Type</th><th>Grid</th><th class="num">PUE</th><th class="num">Servers</th><th>Owned by</th><th class="num">kWh/yr</th><th class="num">kg CO₂e/yr</th><th class="num">Bills $/yr</th></tr>` +
    (X.locations || []).map((h) => `<tr><td><b>${esc(h.hosting_location)}</b></td><td>${esc(h.hosting)}${h.hosting === "cloud" ? " · " + esc(h.provider) : ""}</td><td>${esc(h.grid)} ${glabel(h.grid_label)}</td><td class="num">${h.pue}</td><td class="num">${h.servers}</td><td class="small">${esc(h.owners.join("; "))}</td><td class="num">${fmt.n(h.facility_kwh_yr)}</td><td class="num">${fmt.n(h.kg_co2e_yr)}</td><td class="num">${fmt.usd(h.bill_usd_yr)}</td></tr>`).join("");
}

// ------------------------------------------------------------------ admin: alert settings
let ADMIN = "";
try { ADMIN = sessionStorage.getItem("gs_admin") || ""; } catch (e) { ADMIN = ""; }
async function adminCall(path, body) {
  const r = await fetch(path, { method: body === undefined ? "GET" : "POST", headers: { Authorization: "Bearer " + ADMIN, "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body), cache: "no-store" });
  let data = {}; try { data = await r.json(); } catch (e) { data = {}; }
  return { ok: r.ok, status: r.status, data };
}
const LISTS = ["email.admin_emails", "email.other_emails", "sms.to_numbers", "sensitive_devices"];
function setField(name, v) {
  const el = $("alertForm").elements[name]; if (!el) return;
  if (el.type === "checkbox") el.checked = !!v; else el.value = Array.isArray(v) ? v.join(", ") : (v ?? "");
}
function fillForm(s, meta) {
  ["enabled", "min_severity", "cooldown_minutes", "max_per_hour", "evaluate_seconds", "notify_resolved", "dashboard_url", "sensitive_devices"].forEach((k) => setField(k, s[k]));
  Object.entries(s.channels).forEach(([ch, c]) => Object.entries(c).forEach(([k, v]) => setField(ch + "." + k, v)));
  document.querySelectorAll("[data-secret]").forEach((el) => { const [ch, f] = el.dataset.secret.split("."); el.value = ""; el.placeholder = s.channels[ch][f + "_set"] ? "(saved - leave blank to keep)" : "not set"; });
  $("catBoxes").innerHTML = Object.entries(meta.categories).map(([k, label]) => `<label><input type="checkbox" data-cat="${esc(k)}" ${s.categories[k] ? "checked" : ""}> ${esc(label)}</label>`).join("");
  const regs = [...new Set([...(meta.regions || []), ...s.regions])];
  $("regBoxes").innerHTML = regs.map((r) => `<label><input type="checkbox" data-reg="${esc(r)}" ${s.regions.includes(r) ? "checked" : ""}> ${esc(r)}</label>`).join("") || "<span class='muted small'>No regions reported yet</span>";
}
function readForm() {
  const f = $("alertForm").elements, out = { channels: { email: {}, sms: {}, push: {}, webhook: {} } };
  [...f].forEach((el) => {
    if (!el.name) return;
    let v = el.type === "checkbox" ? el.checked : el.type === "number" ? Number(el.value) : el.value.trim();
    if (LISTS.includes(el.name)) v = v ? v.split(/[,;\s]+/).filter(Boolean) : [];
    if (el.name.includes(".")) { const [ch, k] = el.name.split("."); out.channels[ch][k] = v; } else out[el.name] = v;
  });
  out.categories = {}; document.querySelectorAll("[data-cat]").forEach((c) => { out.categories[c.dataset.cat] = c.checked; });
  out.regions = [...document.querySelectorAll("[data-reg]:checked")].map((c) => c.dataset.reg);
  return out;
}
async function loadAdmin() {
  if (!ADMIN) { $("adminStatus").textContent = "Enter the admin token."; return; }
  const r = await adminCall("/api/settings/alerts");
  if (!r.ok) { $("adminStatus").textContent = r.status === 401 ? "Admin token not accepted." : (r.data.error || "HTTP " + r.status); $("alertForm").hidden = true; return; }
  try { sessionStorage.setItem("gs_admin", ADMIN); } catch (e) {}
  $("adminStatus").textContent = "Unlocked for this browser tab."; $("alertForm").hidden = false; fillForm(r.data.settings, r.data);
}
$("adminLoad").addEventListener("click", () => { ADMIN = $("adminToken").value.trim() || ADMIN; $("adminToken").value = ""; loadAdmin(); });
$("alertForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const r = await adminCall("/api/settings/alerts", readForm());
  $("alertResult").textContent = r.ok ? "Saved " + new Date().toLocaleTimeString() + (r.data.settings.enabled ? " · notifications ON" : " · notifications OFF") : "Not saved: " + (r.data.error || r.status);
  if (r.ok) loadAdmin();
});
document.querySelectorAll("button.test").forEach((b) => b.addEventListener("click", async () => {
  $("alertResult").textContent = "Saving and sending test via " + b.dataset.ch + "...";
  const s = await adminCall("/api/settings/alerts", readForm());
  if (!s.ok) { $("alertResult").textContent = "Not saved: " + (s.data.error || s.status); return; }
  const r = await adminCall("/api/settings/alerts/test", { channel: b.dataset.ch });
  $("alertResult").textContent = r.ok ? Object.entries(r.data.results).map(([k, v]) => `${k}: ${v}`).join("\n") : (r.data.error || r.status);
}));
$("evalNow").addEventListener("click", async () => {
  const r = await adminCall("/api/events/evaluate", {});
  $("alertResult").textContent = r.ok ? `Evaluated: ${r.data.new} new, ${r.data.resolved} resolved. Notified: ${JSON.stringify(r.data.notified)}` : (r.data.error || r.status);
  poll(true);
});
if (ADMIN) loadAdmin();

// ------------------------------------------------------------------ agents: own footprint and signed run-time settings
let AGENTS = null;
const AG_SEL = new Set();
const ago = (ts) => { const s = Date.now() / 1000 - ts; return s < 90 ? Math.round(s) + " s ago" : s < 5400 ? Math.round(s / 60) + " min ago" : Math.round(s / 3600) + " h ago"; };
const REMOTE_LABEL = { on: ["okpill", "signed changes"], off: ["warnpill", "opted out on device"], no_key: ["warnpill", "no approver key"], no_crypto: ["badpill", "cannot verify"] };
function agentRows() {
  if (!AGENTS) return [];
  const site = $("agSite").value, onlyOff = $("agOnlyOff").checked;
  return AGENTS.agents.filter((a) => (!site || a.site === site) && (!onlyOff || !a.in_sync));
}
function renderAgents() {
  if (!AGENTS) return;
  const fp = AGENTS.footprint, m = fp.measured;
  $("fpBasis").textContent = `measured on ${m.agents_reporting} ${fp.basis}; scaled to ${fp.fleet_agents.toLocaleString()} agents`;
  $("agKpis").innerHTML = kpi("Agent CPU (average)", m.agent_cpu_percent == null ? "-" : m.agent_cpu_percent.toFixed(2) + "%", "share of the whole computer, measured by each agent") +
    kpi("Agent memory (average)", m.agent_rss_mb == null ? "-" : Math.round(m.agent_rss_mb) + " MB", "measured by each agent") +
    kpi("GreenSight itself", fmt.n(fp.total_kwh) + " kWh/yr", `${fp.total_t} t CO₂e a year at ${fp.fleet_agents.toLocaleString()} agents (estimate)`) +
    kpi("Share of what it saves", fp.share_of_savings_carbon + "%", `of the 115 t CO₂e it avoids (target under ${fp.target_percent}%)`, fp.share_of_savings_carbon < fp.target_percent ? "good" : "bad");
  $("fpTable").innerHTML = "<thead><tr><th>Part</th><th>Compute and memory</th><th>kWh a year</th><th>How it is worked out</th></tr></thead><tbody>" +
    fp.rows.map((r) => `<tr><td><b>${esc(r.part)}</b></td><td>${esc(r.use)}</td><td>${r.kwh == null ? "-" : esc(r.kwh.toLocaleString())}</td><td class="small">${esc(r.basis)}</td></tr>`).join("") +
    `<tr><td><b>Total</b></td><td></td><td><b>${fp.total_kwh.toLocaleString()}</b></td><td class="small">${fp.total_t} t CO₂e a year incl. making the server; grid ${fp.grid_kg_per_kwh} kg CO₂e/kWh (eGRID2023 U.S.)</td></tr></tbody>`;
  $("fpNote").textContent = `Server process now: ${m.server_cpu_percent_of_core}% of one core${m.server_rss_mb ? ", " + m.server_rss_mb + " MB" : ""}. Average stored reading ${m.avg_reading_bytes} bytes. Controls that keep this small: agents never keep a computer awake, read less often on battery or in Eco mode, upload in batches, and raw readings are kept 30 days.`;
  const sites = [...new Set(AGENTS.agents.map((a) => a.site).filter(Boolean))].sort();
  const cur = $("agSite").value;
  $("agSite").innerHTML = `<option value="">All sites</option>` + sites.map((s) => `<option ${s === cur ? "selected" : ""}>${esc(s)}</option>`).join("");
  const rows = agentRows();
  $("agCount").textContent = `${AGENTS.agents.filter((a) => a.fresh).length} reporting · ${AGENTS.agents.filter((a) => !a.in_sync).length} waiting for a change`;
  $("agTable").querySelector("tbody").innerHTML = rows.map((a) => {
    const s = a.status, rl = REMOTE_LABEL[s.remote_config] || ["warnpill", s.remote_config || "-"];
    return `<tr><td><input type="checkbox" data-ag="${esc(a.device)}" ${AG_SEL.has(a.device) ? "checked" : ""}></td>
      <td><b>${esc(a.device)}</b>${a.sensitive ? ' <span class="badpill">sensitive</span>' : ""}${a.source === "simulated" ? ' <span class="muted small">sim</span>' : ""}${s.settings_error ? `<div class="small" style="color:#9A3328">${esc(s.settings_error)}</div>` : ""}</td>
      <td>${esc(a.site || "-")}</td><td><span class="${rl[0]}">${esc(rl[1])}</span></td>
      <td>#${esc(s.settings_seq || 0)}${a.in_sync ? "" : ` <span class="warnpill">#${esc(a.desired_seq)} waiting</span>`}</td>
      <td>${esc(s.mode || "-")}${s.paused ? ' <span class="warnpill">paused</span>' : ""}</td>
      <td>${esc(s.interval_seconds ?? "-")} s / ${esc(s.upload_every_seconds ?? "-")} s</td>
      <td>${s.cpu_percent == null ? "-" : s.cpu_percent.toFixed(2) + "%"}</td><td>${s.rss_mb == null ? "-" : Math.round(s.rss_mb) + " MB"}</td>
      <td class="small">${a.fresh ? ago(a.last_seen) : '<span class="warnpill">' + ago(a.last_seen) + "</span>"}</td></tr>`;
  }).join("") || `<tr><td colspan="10" class="muted">No agents have reported yet.</td></tr>`;
  $("agSelN").textContent = AG_SEL.size;
  const pend = AGENTS.changes.filter((c) => c.status === "pending");
  const keyMsg = AGENTS.key.configured ? `Approver key fingerprint ${AGENTS.key.fingerprint}${AGENTS.key.server_can_verify ? " · server also checks signatures" : " · agents check signatures"}` : "No approver public key on the server: changes cannot be delivered (launch.py creates one).";
  $("agPending").innerHTML = `<div class="muted small">${esc(keyMsg)}</div>` + (pend.map((c) => {
    let body = {}; try { body = JSON.parse(c.payload); } catch (e) { body = {}; }
    const st = body.settings || {};
    return `<div class="pend" data-seq="${c.seq}"><b>Change #${c.seq}</b> proposed by ${esc(c.proposed_by)} · ${esc(ago(c.created))} · <b>${c.n_targets}</b> agent(s)${c.n_targets > AGENTS.limits.large_change ? ' <span class="warnpill">large change</span>' : ""}
      <div>${esc(c.summary)}</div><div class="muted small">Reason: ${esc(c.note || "-")} · Agents: ${esc(c.targets_preview.join(", "))}${c.n_targets > c.targets_preview.length ? " ..." : ""} · Must be picked up by ${new Date(c.valid_until * 1000).toLocaleString()}</div>
      <details><summary class="small">Exact text that will be signed</summary><pre>${esc(c.payload)}</pre></details>
      <div class="row small"><input class="apName" placeholder="Approver name (not the proposer)" style="width:220px">
        <label>Approver key file <input type="file" class="apKey" accept=".pem"></label>
        <button class="btn apSign" type="button">Sign and approve</button>
        <button class="btn ghost apCancel" type="button">Cancel change</button><span class="apMsg muted"></span></div>
      ${st.mode === "troubleshoot" ? '<div class="muted small">Troubleshoot switches back to normal by itself at ' + new Date(st.revert_at * 1000).toLocaleTimeString() + ".</div>" : ""}</div>`;
  }).join("") || '<div class="muted small" style="margin-top:6px">Nothing waiting.</div>');
  $("agHist").innerHTML = "<thead><tr><th>#</th><th>Status</th><th>What</th><th>Agents</th><th>Applied</th><th>Proposed</th><th>Approved</th></tr></thead><tbody>" +
    AGENTS.changes.map((c) => `<tr><td>${c.seq}</td><td>${c.status === "approved" ? '<span class="okpill">approved</span>' : c.status === "pending" ? '<span class="warnpill">pending</span>' : '<span class="muted">cancelled</span>'}</td>
      <td class="small">${esc(c.summary)}${c.note ? "<br><span class='muted'>" + esc(c.note) + "</span>" : ""}</td><td>${c.n_targets}</td><td>${c.status === "approved" ? c.applied + " / " + c.n_targets : "-"}</td>
      <td class="small">${esc(c.proposed_by)}</td><td class="small">${esc(c.approved_by || "-")}</td></tr>`).join("") + "</tbody>";
  const au = AGENTS.audit;
  $("agChain").innerHTML = au.chain_ok ? '<span class="okpill">chain intact</span>' : '<span class="badpill">chain broken: entries were changed</span>';
  $("agAudit").innerHTML = "<thead><tr><th>When</th><th>Who</th><th>Action</th><th>#</th><th>Detail</th></tr></thead><tbody>" +
    au.entries.map((e) => `<tr><td class="small">${new Date(e.ts * 1000).toLocaleString()}</td><td>${esc(e.actor)}</td><td>${esc(e.action)}</td><td>${esc(e.seq ?? "")}</td><td class="small">${esc(e.detail)}</td></tr>`).join("") + "</tbody>";
  bindPending();
}
async function loadAgents() {
  try { AGENTS = await api("/api/agents"); renderAgents(); } catch (e) { /* shown by the main status line */ }
}
$("agTable").addEventListener("change", (e) => {
  const id = e.target.dataset && e.target.dataset.ag; if (!id) return;
  if (e.target.checked) AG_SEL.add(id); else AG_SEL.delete(id);
  $("agSelN").textContent = AG_SEL.size;
});
$("agSelAll").addEventListener("change", (e) => { agentRows().forEach((a) => e.target.checked ? AG_SEL.add(a.device) : AG_SEL.delete(a.device)); renderAgents(); });
$("agSite").addEventListener("change", renderAgents);
$("agOnlyOff").addEventListener("change", renderAgents);
$("agAdminLoad").addEventListener("click", () => {
  ADMIN = $("agAdminToken").value.trim() || ADMIN; $("agAdminToken").value = "";
  try { sessionStorage.setItem("gs_admin", ADMIN); } catch (e) {}
  $("agAdminStatus").textContent = ADMIN ? "Admin token set for this tab." : "Enter the admin token.";
});
const PRESETS = {
  normal: { mode: "normal", interval_seconds: 60, upload_every_seconds: 300, pause_h: 0 },
  eco: { mode: "eco", interval_seconds: 300, upload_every_seconds: 900, pause_h: 0 },
  troubleshoot: { mode: "troubleshoot", interval_seconds: 15, troubleshoot_h: 1, pause_h: 0 },
  pause: { mode: "normal", interval_seconds: 60, upload_every_seconds: 300, pause_h: 24 },
  defaults: { mode: "normal", interval_seconds: 60, upload_every_seconds: 300, on_battery: "slow", pause_h: 0, chk_gpu: true, chk_sleep_settings: true, chk_encryption: true, chk_dark_data: true },
};
document.querySelectorAll("[data-preset]").forEach((b) => b.addEventListener("click", () => {
  const f = $("agForm").elements;
  Object.entries(PRESETS[b.dataset.preset]).forEach(([k, v]) => { if (f[k]) { if (f[k].type === "checkbox") f[k].checked = v; else f[k].value = v; } });
}));
function agTargets() {
  const scope = $("agForm").elements.scope.value;
  if (scope === "selected") return [...AG_SEL];
  if (scope === "site") return AGENTS.agents.filter((a) => a.site && a.site === $("agSite").value).map((a) => a.device);
  return AGENTS.agents.map((a) => a.device);
}
$("agForm").addEventListener("input", () => { if (AGENTS) $("agLargeRow").hidden = agTargets().length <= AGENTS.limits.large_change; });
$("agForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  if (!ADMIN) { $("agResult").textContent = "Unlock with the admin token first."; return; }
  const f = $("agForm").elements, now = Math.floor(Date.now() / 1000), mode = f.mode.value;
  const settings = { mode, upload_every_seconds: Number(f.upload_every_seconds.value), on_battery: f.on_battery.value,
    checks: { gpu: f.chk_gpu.checked, sleep_settings: f.chk_sleep_settings.checked, encryption: f.chk_encryption.checked, dark_data: f.chk_dark_data.checked } };
  if (mode !== "troubleshoot") settings.interval_seconds = Number(f.interval_seconds.value);
  else settings.revert_at = now + 3600 * Math.min(24, Math.max(1, Number(f.troubleshoot_h.value) || 1));
  if (Number(f.pause_h.value) > 0) settings.pause_until = now + Math.round(3600 * Math.min(168, Number(f.pause_h.value)));
  const targets = agTargets();
  if (!targets.length) { $("agResult").textContent = "Choose at least one agent."; return; }
  const r = await adminCall("/api/agents/changes", { targets, settings, proposed_by: f.proposed_by.value, note: f.note.value, confirm_large: f.confirm_large.checked });
  $("agResult").textContent = r.ok ? `Change #${r.data.seq} proposed for ${targets.length} agent(s). A second person must now sign it.` : "Not proposed: " + (r.data.error || r.status);
  if (r.ok) loadAgents();
});
function pemToDer(pem) {
  const b64 = pem.replace(/-----[^-]+-----/g, "").replace(/\s+/g, "");
  return Uint8Array.from(atob(b64), (c) => c.charCodeAt(0)).buffer;
}
async function signPayload(file, payload) {
  const key = await crypto.subtle.importKey("pkcs8", pemToDer(await file.text()), { name: "Ed25519" }, false, ["sign"]);
  const sig = new Uint8Array(await crypto.subtle.sign({ name: "Ed25519" }, key, new TextEncoder().encode(payload)));
  return btoa(String.fromCharCode(...sig));
}
function bindPending() {
  document.querySelectorAll("#agPending .pend").forEach((box) => {
    const seq = Number(box.dataset.seq), msg = box.querySelector(".apMsg");
    box.querySelector(".apSign").onclick = async () => {
      if (!ADMIN) { msg.textContent = "Unlock with the admin token first."; return; }
      const file = box.querySelector(".apKey").files[0], name = box.querySelector(".apName").value.trim();
      if (!file || !name) { msg.textContent = "Enter your name and choose the approver key file."; return; }
      const c = AGENTS.changes.find((x) => x.seq === seq);
      try {
        const signature = await signPayload(file, c.payload);
        const r = await adminCall("/api/agents/changes/approve", { seq, signature, approved_by: name });
        msg.textContent = r.ok ? "Signed and approved. Agents apply it at their next upload." : "Not approved: " + (r.data.error || r.status);
        if (r.ok) setTimeout(loadAgents, 300);
      } catch (e) { msg.textContent = "Could not sign: " + (e.message || e) + " (needs a current browser and the approver_private_key.pem file)"; }
    };
    box.querySelector(".apCancel").onclick = async () => {
      const r = await adminCall("/api/agents/changes/cancel", { seq, by: box.querySelector(".apName").value.trim() || "admin" });
      msg.textContent = r.ok ? "Cancelled." : (r.data.error || r.status);
      if (r.ok) loadAgents();
    };
  });
}

$("export").addEventListener("click", () => {
  if (!FLEET) return;
  const blob = new Blob([JSON.stringify({ exported: new Date().toISOString(), window_s: Number(winSel.value), fleet: FLEET, business_case: { inputs: M, result: model(M) } }, null, 2)], { type: "application/json" });
  const a = document.createElement("a"); a.href = URL.createObjectURL(blob); a.download = "greensight-assessment.json"; a.click(); setTimeout(() => URL.revokeObjectURL(a.href), 1000);
});
(function mergeLevers() {
  const lv = $("tab-levers"), act = $("tab-actions");
  if (!lv || !act) return;
  const det = document.createElement("details");
  det.className = "card"; det.innerHTML = "<summary><b>Totals by lever</b> <span class='muted small'>(what each kind of change is worth across the monitored devices)</span></summary>";
  [...lv.children].forEach((ch) => det.appendChild(ch));
  act.appendChild(det);
})();
applyRole();
showTab(allowed("guide") ? "guide" : ROLE_HOME[ROLE]);

// ------------------------------------------------------------------ Share: QR code of the read-only viewer link
$("shareBtn").addEventListener("click", async () => {
  $("shareModal").hidden = false; $("shareQr").textContent = "Creating QR code..."; $("shareNote").textContent = "";
  try {
    const r = await api("/api/share-qr");
    $("shareQr").innerHTML = r.svg; $("shareLink").value = r.link;
    $("shareNote").innerHTML = r.local ? "<b>This page is opened on this computer (localhost)</b>, so the code only works here. For the audience, start the share script (simulator/RUN_DEMO_AND_SHARE_WINDOWS.cmd or pilot/server/START_SERVER_AND_SHARE_WINDOWS.cmd, or launch.py --tunnel) and open the public link, then press Share again."
      : "Point a phone camera at the code to open this dashboard (read-only).";
  } catch (e) { $("shareQr").textContent = "Could not create the QR code: " + e.message; }
});
$("shareClose").addEventListener("click", () => { $("shareModal").hidden = true; });
$("shareModal").addEventListener("click", (e) => { if (e.target === $("shareModal")) $("shareModal").hidden = true; });
$("shareCopy").addEventListener("click", async () => {
  try { await navigator.clipboard.writeText($("shareLink").value); $("shareCopy").textContent = "Copied"; }
  catch (e) { $("shareLink").select(); document.execCommand("copy"); $("shareCopy").textContent = "Copied"; }
  setTimeout(() => { $("shareCopy").textContent = "Copy link"; }, 1500);
});
window.addEventListener("resize", () => render());
document.addEventListener("visibilitychange", () => { if (!document.hidden) poll(true); });
poll(true);
