// The control app. Loaded from its own file so the page's CSP can forbid inline scripts.
"use strict";
const $ = (sel, el = document) => el.querySelector(sel);
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
const PANELS = { weather: "Weather", wear: "What to wear", today: "Today", upcoming: "Coming up", messages: "Messages" };
const WEAR_ICONS = ["coat", "hat", "scarf", "gloves", "jacket", "longsleeve", "tshirt", "umbrella", "windbreaker", "sunglasses", "suncream"];
const WEAR_NAMES = { longsleeve: "long sleeves", tshirt: "T-shirt", windbreaker: "windproof jacket", suncream: "sun cream" };
const TABS = [
  ["home", "Home", '<path d="M4 11l8-7 8 7v9h-5v-6H9v6H4z"/>'],
  ["schedule", "Schedule", '<circle cx="12" cy="12" r="8"/><path d="M12 7v5l3 2"/>'],
  ["content", "Content", '<path d="M5 6h14M5 12h14M5 18h9"/>'],
  ["art", "Art", '<rect x="4" y="5" width="16" height="14" rx="1"/><path d="M4 16l5-5 4 4 3-3 4 4"/><circle cx="15" cy="9.5" r="1.2"/>'],
  ["messages", "Messages", '<path d="M4 5h16v11H9l-5 4z"/>'],
  ["settings", "Settings", '<circle cx="12" cy="12" r="3"/><path d="M12 3v3M12 18v3M3 12h3M18 12h3M5.6 5.6l2.1 2.1M16.3 16.3l2.1 2.1M5.6 18.4l2.1-2.1M16.3 7.7l2.1-2.1"/>'],
];

let token = "";
try { token = localStorage.getItem("frame-admin-token") || ""; } catch (e) { /* private mode */ }
let tab = "home", settings = null, statusData = null, previewWindow = "", timer = null;

// Success notes fade; an error stays until it is tapped, so it can be read at any pace.
function toast(msg, err) {
  const t = $("#toast");
  t.textContent = msg; t.className = "on" + (err ? " err" : "");
  t.setAttribute("role", err ? "alert" : "status");
  t.title = err ? "Tap to close" : "";
  clearTimeout(toast.t);
  if (!err) toast.t = setTimeout(() => (t.className = ""), 1800);
}
document.addEventListener("click", e => { if (e.target.id === "toast") e.target.className = ""; });

async function api(method, path, body) {
  let r;
  try {
    r = await fetch("/v1" + path, {
      method, cache: "no-store",
      headers: { Authorization: "Bearer " + token, ...(body ? { "Content-Type": "application/json" } : {}) },
      body: body ? JSON.stringify(body) : undefined,
    });
  } catch (e) {
    throw new Error("Could not reach the server, so nothing changed. Check the connection and try again.");
  }
  if (r.status === 401 || r.status === 403) { signOut(); throw new Error("Sign in again"); }
  if (!r.ok) {
    let detail = "HTTP " + r.status;
    try {
      const j = await r.json();
      detail = Array.isArray(j.detail) ? "Not saved. " + j.detail.map(plainProblem).join(" ") : j.detail || detail;
    } catch (e) { /* not JSON */ }
    throw new Error(detail);
  }
  return r.status === 204 ? null : r.json();
}
const run = (fn, ok) => async (...a) => { try { await fn(...a); if (ok) toast(ok); } catch (e) { toast(e.message, true); } };

// A validation problem in words: the field's own name, not its path in the data.
function plainProblem(d) {
  const field = [...(d.loc || [])].reverse().find(x => typeof x === "string" && x !== "body") || "a value";
  const msg = String(d.msg || "").replace(/^Value error, /, "").replace(/^String should match pattern .*/, "use a time like 07:30");
  return `Check ${field.replace(/_/g, " ")}: ${msg}.`;
}

function signOut() {
  token = ""; try { localStorage.removeItem("frame-admin-token"); } catch (e) { /* ignore */ }
  clearInterval(timer); $("#nav").hidden = true; signIn();
}
function signIn() {
  $("#app").innerHTML = `<h1>Frame Control</h1>
    <form class="card" id="f"><h2>Sign in</h2>
    <p class="muted" style="margin-top:0">Paste the admin token. The backend prints it on first start, or you set it with <code>FRAME_ADMIN_TOKEN</code>.</p>
    <label for="tok">Admin token</label><input id="tok" type="password" autocomplete="current-password" required>
    <div class="row" style="margin-top:14px"><button class="primary">Sign in</button></div></form>`;
  $("#f").onsubmit = async e => {
    e.preventDefault(); token = $("#tok").value.trim();
    try {
      const r = await fetch("/v1/settings", { headers: { Authorization: "Bearer " + token } });
      if (!r.ok) throw new Error();
      try { localStorage.setItem("frame-admin-token", token); } catch (e2) { /* ignore */ }
      start();
    } catch (err) { token = ""; toast("That token was not accepted", true); }
  };
}

async function start() {
  try { settings = await api("GET", "/settings"); } catch (e) { return; }
  const nav = $("#nav"); nav.hidden = false;
  nav.innerHTML = TABS.map(([id, name, icon]) => `<button data-tab="${id}"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">${icon}</svg>${name}</button>`).join("");
  nav.onclick = e => { const b = e.target.closest("button"); if (b) show(b.dataset.tab); };
  clearInterval(timer);
  timer = setInterval(() => { if (tab === "home" && !document.hidden) refreshStatus(); }, 15000);
  show(tab);
}
// Unsaved edits: a tab with a Save button remembers how it looked when it opened (or was
// last saved); leaving it with changes asks first, and leaving drops the unsaved changes.
let pristine = null;
function formState() {
  const fields = [...document.querySelectorAll("#app input, #app select, #app textarea, #app [aria-checked], #app [aria-pressed]")]
    .filter(el => !el.closest("[data-nosave]"))
    .map(el => el.matches("input[type=checkbox]") ? el.checked
      : el.matches("input, select, textarea") ? el.value
      : el.getAttribute("aria-checked") || el.getAttribute("aria-pressed"));
  return JSON.stringify([settings, fields]);
}
const markClean = () => { pristine = $("#save") ? formState() : null; };
const unsaved = () => pristine !== null && formState() !== pristine;
window.addEventListener("beforeunload", e => { if (unsaved()) { e.preventDefault(); e.returnValue = ""; } });

async function show(name) {
  if (unsaved() && !confirm("Some changes here are not saved yet. Leave without saving them?")) return;
  if (pristine !== null) { try { settings = await api("GET", "/settings"); } catch (e) { /* keep what we have */ } }
  pristine = null;
  tab = name;
  document.querySelectorAll("#nav button").forEach(b => {
    b.classList.toggle("on", b.dataset.tab === name);
    if (b.dataset.tab === name) b.setAttribute("aria-current", "page"); else b.removeAttribute("aria-current");
  });
  await ({ home, schedule, content, art, messages, settings: settingsTab })[name]();
  markClean();
  window.scrollTo(0, 0);
}
async function saveSettings(msg) {
  settings = await api("PUT", "/settings", settings);
  markClean();
  toast(msg || "Saved");
}

// ---------------------------------------------------------------- Home
const MODE = { ambient: "Showing art", briefing: "Showing the briefing", alert: "Showing an alert", off: "Screen off" };
const hm = iso => iso ? iso.slice(11, 16) : "";
function ago(sec) { return sec == null ? "never" : sec < 90 ? "just now" : sec < 5400 ? Math.round(sec / 60) + " min ago" : Math.round(sec / 3600) + " h ago"; }

function home() {
  $("#app").innerHTML = `<h1>Frame</h1>
    <div class="card" id="status"><span class="muted">Loading…</span></div>
    <div class="card"><h2>Quick actions</h2>
      <div class="actions">
        <button data-act="show" data-min="15">Briefing 15 min</button>
        <button data-act="show" data-min="30">Briefing 30 min</button>
        <button data-act="show" data-min="60">Briefing 60 min</button>
        <button data-act="pin" id="pin">Briefing until I switch back</button>
        <button data-act="art" data-in="app" aria-pressed="${(settings.art || {}).show_in !== "samsung"}">My art</button>
        <button data-act="art" data-in="samsung" aria-pressed="${(settings.art || {}).show_in === "samsung"}">Samsung Art Mode</button>
        <button data-act="hide_today" id="hide">Hide today</button>
        <button data-act="guest" id="guest">Guest mode</button>
      </div>
      <p class="muted small" id="follow" style="margin-bottom:0">The TV follows within about a minute.</p>
    </div>
    <div class="card"><h2>Preview</h2>
      <div class="chips" id="pv" style="margin-bottom:12px"></div>
      <div class="preview"><iframe id="frame" title="Dashboard preview"></iframe></div>
    </div>`;
  $(".actions").onclick = run(async e => {
    const b = e.target.closest("button"); if (!b) return;
    let action = b.dataset.act, body;
    if (b.dataset.in && (settings.art || {}).show_in !== b.dataset.in) {
      settings.art = { ...settings.art, show_in: b.dataset.in };
      settings = await api("PUT", "/settings", settings);
    }
    if (action === "guest") body = { action: statusData && statusData.guest_mode ? "guest_off" : "guest_on" };
    else if (action === "hide_today" && statusData && statusData.overrides.hide_date) body = { action: "unhide" };
    else body = { action, minutes: +b.dataset.min || 30 };
    const res = await api("POST", "/override", body);
    settings = await api("GET", "/settings");
    await refreshStatus(); setPreview(previewWindow, true);
    const quietArt = res.overrides && res.overrides.art_shown_until;
    document.querySelectorAll(".actions [data-in]").forEach(x => x.setAttribute("aria-pressed", String(x.dataset.in === (settings.art.show_in || "app"))));
    if (quietArt) toast(`Quiet hours: your art shows until ${new Date(quietArt).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}, then the TV goes back to Samsung's Art Mode.`);
    else if (action === "art" && res.now && res.now.mode === "off") toast("Quiet hours: the TV stays in Samsung's Art Mode until they end.");
    else toast(statusData && statusData.controller.online ? "Done. The TV follows within a minute."
      : "Saved. The TV changes once the controller at home is running.");
  });
  const wins = [["", "Now"], ...settings.windows.map(w => [w.id, w.name])];
  $("#pv").innerHTML = wins.map(([id, name]) => `<button class="chip" data-w="${esc(id)}">${esc(name)}</button>`).join("");
  $("#pv").onclick = e => { const b = e.target.closest("button"); if (b) setPreview(b.dataset.w); };
  setPreview(previewWindow, true);
  refreshStatus();
}
function setPreview(id, force) {
  if (id === previewWindow && !force) return;
  previewWindow = id;
  document.querySelectorAll("#pv button").forEach(b => b.classList.toggle("on", b.dataset.w === id));
  const f = $("#frame"); if (!f) return;
  f.src = "about:blank";
  setTimeout(() => (f.src = `/dashboard/index.html?t=${Date.now()}#preview=1&token=${encodeURIComponent(token)}${id ? "&window=" + encodeURIComponent(id) : ""}`), 30);
}
async function refreshStatus() {
  let s; try { s = statusData = await api("GET", "/status"); } catch (e) { return; }
  const el = $("#status"); if (!el) return;
  const c = s.controller, hb = c.heartbeat || {}, tv = hb.tv || {};
  const until = s.overrides.pinned ? " until you go back to art" : s.until && s.mode !== "ambient" ? ` until ${hm(s.until)}` : "";
  const next = s.next_briefing ? `Next briefing ${hm(s.next_briefing.start)}${s.next_briefing.start.slice(0, 10) !== s.time.slice(0, 10) ? " tomorrow" : ""}` : "No briefing in the next 48 hours";
  const tvLine = !c.heartbeat ? "No controller has checked in yet"
    : !c.online ? `Controller offline, last seen ${ago(c.seconds_ago)}`
    : tv.power === false ? "TV is off" : tv.app_visible ? "TV is showing the dashboard" : tv.art_mode ? "TV is in Art Mode" : tv.power ? "TV is in use" : "TV state unknown";
  const wxAge = s.weather.age_seconds;
  const problems = [
    hb.problem ? `Controller: ${hb.problem}` : "",
    s.weather.error ? `Weather: ${s.weather.error}` : "",
    ...Object.entries(s.calendar_errors).map(([id, e]) => `Calendar ${id}: ${e}`),
  ].filter(Boolean);
  el.innerHTML = `<h2>Status</h2>
    <div class="big">${MODE[s.mode] || s.mode}${until}</div>
    <p class="muted" style="margin:6px 0 12px">${esc(next)}${s.overrides.hide_date ? " · briefings hidden today" : ""}${s.guest_mode ? " · guest mode on" : ""}</p>
    <div><span class="dot ${!c.heartbeat ? "" : c.online ? "ok" : "bad"}"></span>${esc(tvLine)}</div>
    <div class="muted small" style="margin-top:6px">Controller check-in: ${ago(c.seconds_ago)}${c.last_action ? ` · last action: ${esc(c.last_action.action)}` : ""} · weather data: ${wxAge == null ? "none yet" : ago(wxAge)}${s.demo ? " · demo data" : ""}</div>
    ${problems.map(p => `<div class="small" style="color:var(--amber);margin-top:6px">${esc(p)}</div>`).join("")}`;
  // Without a running controller nothing reaches the TV: say so where the buttons are.
  const follow = $("#follow");
  if (follow) {
    follow.textContent = c.online ? "The TV follows within about a minute."
      : "The controller at home is not running, so the TV will not change. Start it (README: Controller at home) and the TV catches up within a minute.";
    follow.style.color = c.online ? "" : "var(--amber)";
  }
  const hide = $("#hide"), guest = $("#guest"), pin = $("#pin");
  if (pin) pin.classList.toggle("on", !!s.overrides.pinned);
  if (hide) { hide.textContent = s.overrides.hide_date ? "Show today again" : "Hide today"; hide.classList.toggle("on", !!s.overrides.hide_date); }
  if (guest) { guest.textContent = s.guest_mode ? "Guest mode: on" : "Guest mode"; guest.classList.toggle("on", s.guest_mode); }
}

// ---------------------------------------------------------------- Schedule
function schedule() {
  const s = settings;
  $("#app").innerHTML = `<h1>Schedule</h1>
    <div class="card"><h2>Briefing windows</h2><div id="wins"></div>
      <button id="addw" style="margin-top:12px">Add a window</button></div>
    <div class="card"><h2>Quiet hours</h2>
      <label class="check"><input type="checkbox" id="q-on" ${s.quiet_hours.enabled ? "checked" : ""}>Screen off overnight</label>
      <div class="row"><input type="time" id="q-s" value="${s.quiet_hours.start}" aria-label="Quiet hours start"><span class="muted">to</span><input type="time" id="q-e" value="${s.quiet_hours.end}" aria-label="Quiet hours end"></div></div>
    <div class="card"><h2>Alerts</h2>
      <label class="check"><input type="checkbox" id="a-on" ${s.alerts.enabled ? "checked" : ""}>High-priority messages may interrupt the art</label>
      <div class="row"><input type="time" id="a-s" value="${s.alerts.start}" aria-label="Alerts from"><span class="muted">to</span><input type="time" id="a-e" value="${s.alerts.end}" aria-label="Alerts until">
        <span class="muted">for</span><input type="number" id="a-m" min="1" max="120" value="${s.alerts.minutes}" style="width:84px" aria-label="Alert minutes"><span class="muted">min</span></div></div>
    <div class="savebar"><button class="primary" id="save">Save schedule</button></div>`;
  const draw = () => {
    $("#wins").innerHTML = s.windows.map((w, i) => `<div class="item" data-i="${i}">
      <div class="row"><input class="grow" data-f="name" value="${esc(w.name)}" aria-label="Window name">
        <label class="check" style="margin:0"><input type="checkbox" data-f="enabled" ${w.enabled ? "checked" : ""}>On</label>
        <button class="ghost" data-del aria-label="Delete window ${esc(w.name)}">Delete</button></div>
      <div class="row" style="margin-top:10px"><input type="time" data-f="start" value="${w.start}" aria-label="Start"><span class="muted">to</span><input type="time" data-f="end" value="${w.end}" aria-label="End">
        <select data-f="day_offset" style="width:auto" aria-label="Which day it shows"><option value="0" ${w.day_offset ? "" : "selected"}>Shows today</option><option value="1" ${w.day_offset ? "selected" : ""}>Shows tomorrow</option></select></div>
      <label>Days</label><div class="chips">${DAYS.map((d, n) => `<button type="button" class="chip ${w.days.includes(n) ? "on" : ""}" data-day="${n}" aria-pressed="${w.days.includes(n)}">${d}</button>`).join("")}</div>
      <label>Panels</label><div class="chips">${Object.entries(PANELS).map(([k, v]) => `<button type="button" class="chip ${w.panels.includes(k) ? "on" : ""}" data-panel="${k}" aria-pressed="${w.panels.includes(k)}">${v}</button>`).join("")}</div>
    </div>`).join("") || `<p class="muted">No windows yet. The TV stays on art.</p>`;
  };
  draw();
  const wins = $("#wins");
  wins.onchange = e => {
    const w = s.windows[e.target.closest(".item").dataset.i], f = e.target.dataset.f; if (!f) return;
    w[f] = f === "enabled" ? e.target.checked : f === "day_offset" ? +e.target.value : e.target.value;
  };
  wins.onclick = e => {
    const item = e.target.closest(".item"); if (!item) return;
    const w = s.windows[item.dataset.i], b = e.target.closest("button"); if (!b) return;
    const flip = (list, v) => list.includes(v) ? list.filter(x => x !== v) : [...list, v];
    if (b.dataset.day != null) w.days = flip(w.days, +b.dataset.day).sort();
    else if (b.dataset.panel) w.panels = Object.keys(PANELS).filter(p => flip(w.panels, b.dataset.panel).includes(p));
    else if ("del" in b.dataset) { if (!confirm(`Delete the window "${w.name}"?`)) return; s.windows.splice(item.dataset.i, 1); }
    draw();
  };
  $("#addw").onclick = () => {
    s.windows.push({ id: "w" + Date.now().toString(36), name: "New window", enabled: true, days: [0, 1, 2, 3, 4, 5, 6], start: "12:00", end: "12:30", day_offset: 0, panels: Object.keys(PANELS) });
    draw();
  };
  $("#save").onclick = run(async () => {
    s.quiet_hours = { enabled: $("#q-on").checked, start: $("#q-s").value, end: $("#q-e").value };
    s.alerts = { enabled: $("#a-on").checked, start: $("#a-s").value, end: $("#a-e").value, minutes: +$("#a-m").value };
    await saveSettings("Schedule saved");
  });
}

// ---------------------------------------------------------------- Content
async function content() {
  const s = settings, c = s.clothing, unit = s.units === "imperial" ? "°F" : "°C", speed = s.units === "imperial" ? "mph" : "km/h";
  $("#app").innerHTML = `<h1>Content</h1>
    <div class="card" data-nosave><h2>Reminders</h2><div id="rems"><span class="muted">Loading…</span></div>
      <form class="row" id="remf" style="margin-top:12px"><input class="grow" id="rem-t" maxlength="80" placeholder="Add a reminder" aria-label="Reminder" required>
        <input type="date" id="rem-d" aria-label="Due date"><button class="primary">Add</button></form></div>
    <div class="card"><h2>Calendars</h2>
      <p class="muted small" style="margin-top:0">Paste a calendar's secret ICS link. Google, iCloud, Microsoft 365 and Nextcloud can all publish one. Only the time and title are shown; private events show as "Busy".</p>
      <div id="cals"></div><button id="addc" style="margin-top:10px">Add a calendar</button>
      <label for="hide-w">Hide events containing these words (comma separated)</label><input id="hide-w" value="${esc(s.hide_words.join(", "))}">
      <label for="key-w">Timed events with these words also appear in "Coming up"</label><input id="key-w" value="${esc(s.key_words.join(", "))}"></div>
    <div class="card"><h2>Weather</h2>
      <label for="loc-n">Place name</label><input id="loc-n" value="${esc(s.location.name)}">
      <div class="grid2"><div><label for="loc-la">Latitude</label><input id="loc-la" type="number" step="any" style="width:100%" value="${s.location.latitude}"></div>
        <div><label for="loc-lo">Longitude</label><input id="loc-lo" type="number" step="any" style="width:100%" value="${s.location.longitude}"></div></div>
      <div class="row" style="margin-top:10px"><input class="grow" id="loc-q" data-nosave placeholder="Search for a town" aria-label="Search for a town"><button id="loc-find">Find</button></div><div id="loc-r" class="chips" style="margin-top:8px"></div>
      <div class="grid2"><div><label for="loc-tz">Time zone</label><input id="loc-tz" value="${esc(s.location.timezone)}"></div>
        <div><label for="units">Units</label><select id="units"><option value="metric">°C, km/h</option><option value="imperial" ${s.units === "imperial" ? "selected" : ""}>°F, mph</option></select></div></div></div>
    <div class="card"><h2>What to wear</h2>
      <p class="muted small" style="margin-top:0">The coldest feels-like temperature of the day picks one line. Rain, wind and sun add to it.</p>
      <table id="bands"></table><button id="addb" style="margin-top:8px">Add a band</button>
      <div class="grid2"><div><label for="c-rain">Umbrella from rain chance (%)</label><input id="c-rain" type="number" min="0" max="100" style="width:100%" value="${c.rain_pct}"></div>
        <div><label for="c-gust">Windproof from gusts (${speed})</label><input id="c-gust" type="number" min="0" style="width:100%" value="${c.gust_kmh}"></div>
        <div><label for="c-uv">Sun care from UV index</label><input id="c-uv" type="number" min="0" step="0.5" style="width:100%" value="${c.uv_index}"></div>
        <div><label for="c-ds">Daytime hours counted</label><div class="row"><input id="c-ds" type="number" min="0" max="23" value="${c.day_start}" aria-label="Day starts"><span class="muted">to</span><input id="c-de" type="number" min="1" max="24" value="${c.day_end}" aria-label="Day ends"></div></div></div></div>
    <div class="savebar"><button class="primary" id="save">Save content</button></div>`;

  // reminders save immediately; the rest waits for Save
  const drawRems = async () => {
    const list = await api("GET", "/reminders");
    const today = new Date().toLocaleDateString("sv");
    $("#rems").innerHTML = list.map(r => `<div class="item row" data-id="${r.id}"><input type="checkbox" aria-label="Done: ${esc(r.title)}">
      <span class="grow">${esc(r.title)} <span class="small ${r.due < today ? "" : "muted"}" style="${r.due < today ? "color:var(--amber)" : ""}">${r.due === today ? "today" : r.due}</span></span>
      <button class="ghost" aria-label="Delete ${esc(r.title)}">Delete</button></div>`).join("") || `<p class="muted" style="margin:0">Nothing to remember.</p>`;
  };
  run(drawRems)();
  $("#rems").onclick = run(async e => {
    const id = e.target.closest(".item")?.dataset.id; if (!id) return;
    if (e.target.matches("input")) await api("PATCH", "/reminders/" + id, { done: true });
    else if (e.target.matches("button")) await api("DELETE", "/reminders/" + id);
    else return;
    await drawRems();
  });
  $("#remf").onsubmit = run(async e => {
    e.preventDefault();
    await api("POST", "/reminders", { title: $("#rem-t").value, due: $("#rem-d").value || null });
    $("#rem-t").value = ""; await drawRems();
  });

  // Same order as PALETTE in backend/app/calendars.py; used when a calendar has no colour of its own.
  const PALETTE = ["#8fb0cf", "#e0b765", "#a8c293", "#d99a9a", "#b7a3d1", "#86bdb6"];
  const calColour = cal => cal.color || PALETTE[Math.max(0, s.calendars.filter(c => c.enabled).indexOf(cal)) % PALETTE.length];
  const drawCals = () => {
    $("#cals").innerHTML = s.calendars.map((cal, i) => `<div class="item" data-i="${i}"><div class="row">
      <input type="checkbox" data-f="enabled" ${cal.enabled ? "checked" : ""} aria-label="Show ${esc(cal.name)}">
      <input type="color" data-f="color" value="${esc(calColour(cal))}" aria-label="Colour of ${esc(cal.name)}" style="width:44px;padding:2px;flex:0 0 auto">
      <input class="grow" data-f="name" value="${esc(cal.name)}" placeholder="Name" aria-label="Calendar name"><button class="ghost" data-del>Remove</button></div>
      <input data-f="url" value="${esc(cal.url)}" placeholder="https://…/basic.ics" style="margin-top:8px" aria-label="ICS link">
      <div class="calstat" data-stat aria-live="polite"></div></div>`).join("") || `<p class="muted" style="margin:0">No calendars connected.</p>`;
    s.calendars.forEach((cal, i) => checkCal(i));
  };
  // Each link is read once by the backend (POST /v1/calendars/check); a green tick
  // means it was fetched and understood. Results are kept per link while the page is open.
  const TICK = `<svg viewBox="0 0 20 20" aria-hidden="true"><circle cx="10" cy="10" r="9" fill="var(--ok)"/><path d="M5.6 10.4l3 3 5.8-6.6" fill="none" stroke="#17140f" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/></svg>`;
  const WARN = `<svg viewBox="0 0 20 20" aria-hidden="true"><circle cx="10" cy="10" r="9" fill="var(--amber)"/><path d="M10 5.5v5.5M10 14.2v.3" fill="none" stroke="#17140f" stroke-width="2.2" stroke-linecap="round"/></svg>`;
  const AGAIN = `<button type="button" class="ghost again" data-again>Check again</button>`;
  const calChecks = {};
  const showCheck = (i) => {
    const cal = s.calendars[i], el = document.querySelector(`#cals .item[data-i="${i}"] [data-stat]`);
    if (!cal || !el) return;
    const r = cal.url ? calChecks[cal.url] : null;
    if (!cal.url) { el.className = "calstat"; el.innerHTML = ""; return; }
    if (!r || r.busy) { el.className = "calstat"; el.textContent = "Checking the link…"; return; }
    if (r.ok) {
      const n = r.upcoming;
      el.className = "calstat ok";
      el.innerHTML = TICK + `<span><b>Working</b> · ${n ? `${n} event${n === 1 ? "" : "s"}` : "no events"} in the next ${r.days} days${r.name ? ` · “${esc(r.name)}”` : ""}</span>` + AGAIN;
    } else {
      el.className = "calstat bad";
      el.innerHTML = WARN + `<span>${esc(r.error)}</span>` + AGAIN;
    }
  };
  const checkCal = async (i, again) => {
    const cal = s.calendars[i]; if (!cal) return;
    const url = cal.url;
    if (url && (again || !calChecks[url])) {
      calChecks[url] = { busy: true }; showCheck(i);
      try { calChecks[url] = await api("POST", "/calendars/check", { url, fresh: !!again }); }
      catch (e) { calChecks[url] = { ok: false, error: e.message }; }
      // the calendar's own name fills an empty name field
      const now = s.calendars[i];
      if (now && now.url === url && calChecks[url].ok && !now.name && calChecks[url].name) {
        now.name = calChecks[url].name;
        const nameEl = document.querySelector(`#cals .item[data-i="${i}"] [data-f="name"]`);
        if (nameEl) nameEl.value = now.name;
      }
    }
    if (s.calendars[i] && s.calendars[i].url === url) showCheck(i);
  };
  drawCals();
  $("#cals").onchange = e => {
    const i = e.target.closest(".item").dataset.i, cal = s.calendars[i], f = e.target.dataset.f;
    cal[f] = f === "enabled" ? e.target.checked : e.target.value.trim();
    if (f === "url") checkCal(i, true);
  };
  $("#cals").onclick = e => {
    if (e.target.matches("[data-del]")) { s.calendars.splice(e.target.closest(".item").dataset.i, 1); drawCals(); }
    else if (e.target.matches("[data-again]")) checkCal(e.target.closest(".item").dataset.i, true);
  };
  $("#addc").onclick = () => { s.calendars.push({ id: "c" + Date.now().toString(36), name: "", url: "", enabled: true }); drawCals(); };

  const drawBands = () => {
    $("#bands").innerHTML = c.bands.map((b, i) => `<tr data-i="${i}"><td class="muted small" style="white-space:nowrap">${b.below == null ? "warmer" : "below"}</td>
      <td>${b.below == null ? "" : `<input type="number" step="any" data-f="below" value="${b.below}" aria-label="Below ${unit}">`}</td>
      <td style="width:100%"><input data-f="text" value="${esc(b.text)}" aria-label="Advice"></td>
      <td>${b.below == null ? "" : `<button class="ghost" data-del aria-label="Remove band">×</button>`}</td></tr>
      <tr data-i="${i}"><td></td><td colspan="3" style="padding-bottom:12px"><div class="chips">${WEAR_ICONS.map(k => `<button type="button" class="chip ${b.icons.includes(k) ? "on" : ""}" data-icon="${k}" style="min-height:30px;padding:2px 9px;font-size:12px">${WEAR_NAMES[k] || k}</button>`).join("")}</div></td></tr>`).join("");
  };
  drawBands();
  $("#bands").onchange = e => { const b = c.bands[e.target.closest("tr").dataset.i], f = e.target.dataset.f; b[f] = f === "below" ? +e.target.value : e.target.value; };
  $("#bands").onclick = e => {
    const tr = e.target.closest("tr"); if (!tr) return; const b = c.bands[tr.dataset.i];
    if (e.target.dataset.icon) { const k = e.target.dataset.icon; b.icons = b.icons.includes(k) ? b.icons.filter(x => x !== k) : [...b.icons, k]; drawBands(); }
    else if (e.target.matches("[data-del]")) { c.bands.splice(tr.dataset.i, 1); drawBands(); }
  };
  $("#addb").onclick = () => { c.bands.splice(Math.max(0, c.bands.length - 1), 0, { below: 10, text: "", icons: [] }); drawBands(); };

  $("#loc-find").onclick = run(async () => {
    const q = $("#loc-q").value.trim(); if (!q) return;
    const r = await fetch("https://geocoding-api.open-meteo.com/v1/search?count=5&name=" + encodeURIComponent(q)).then(x => x.json());
    const hits = r.results || [];
    $("#loc-r").innerHTML = hits.map((h, i) => `<button class="chip" data-i="${i}">${esc(h.name)}, ${esc(h.admin1 || h.country || "")}</button>`).join("") || `<span class="muted small">No match.</span>`;
    $("#loc-r").onclick = e => {
      const h = hits[e.target.dataset.i]; if (!h) return;
      $("#loc-n").value = h.name; $("#loc-la").value = h.latitude; $("#loc-lo").value = h.longitude; $("#loc-tz").value = h.timezone;
    };
  });

  const words = id => $(id).value.split(",").map(w => w.trim()).filter(Boolean);
  $("#save").onclick = run(async () => {
    s.hide_words = words("#hide-w"); s.key_words = words("#key-w");
    s.calendars = s.calendars.filter(cal => cal.url);
    s.calendars.forEach(cal => { cal.name = cal.name || "Calendar"; });
    s.location = { name: $("#loc-n").value.trim(), latitude: +$("#loc-la").value, longitude: +$("#loc-lo").value, timezone: $("#loc-tz").value.trim() };
    s.units = $("#units").value;
    Object.assign(c, { rain_pct: +$("#c-rain").value, gust_kmh: +$("#c-gust").value, uv_index: +$("#c-uv").value, day_start: +$("#c-ds").value, day_end: +$("#c-de").value });
    await saveSettings("Content saved");
  });
}

// ---------------------------------------------------------------- Messages
// One tap puts the emoji at the cursor; the phone's own emoji keyboard still works too.
const EMOJI = ["❤️", "😊", "😂", "👍", "🎉", "🙏", "😘", "😴", "🍕", "☕", "🎂", "🏠", "🚗", "⏰"];
function messages() {
  $("#app").innerHTML = `<h1>Messages</h1>
    <form class="card" id="mf"><h2>Write a message</h2>
      <textarea id="m-t" rows="2" maxlength="140" placeholder="Anyone in the room may read this" aria-label="Message text" required></textarea>
      <div class="emoji" id="m-em" aria-label="Add an emoji">${EMOJI.map(e => `<button type="button" data-e="${e}" aria-label="Add ${e}">${e}</button>`).join("")}</div>
      <div class="count"><span id="m-n">0</span> / 140</div>
      <label for="m-f">From</label>
      <input id="m-f" maxlength="24" placeholder="Your name, shown with the message (optional)" autocomplete="off" autocapitalize="words">
      <div class="chips" id="m-fc" style="margin-top:8px"></div>
      <div class="grid2"><div><label for="m-p">Priority</label><select id="m-p"><option value="low">Low</option><option value="normal" selected>Normal</option><option value="high">High</option></select></div>
        <div><label for="m-e">Expires</label><select id="m-e"><option value="">End of today</option><option value="60">In 1 hour</option><option value="180">In 3 hours</option><option value="1440">In 24 hours</option><option value="10080">In 7 days</option></select></div></div>
      <div class="row" style="margin-top:14px"><button class="primary">Put on screen</button></div></form>
    <div class="card"><div class="row" style="margin-bottom:10px"><h2 class="grow" style="margin:0">On screen</h2><button class="ghost" id="clear">Clear all</button></div><div id="act"></div></div>
    <div class="card"><h2>Last 30 days</h2><div id="log"></div></div>`;
  $("#m-t").oninput = e => ($("#m-n").textContent = e.target.value.length);
  $("#m-em").onclick = e => {
    const b = e.target.closest("[data-e]"), t = $("#m-t");
    if (!b || t.value.length + b.dataset.e.length > 140) return;
    const at = t.selectionStart ?? t.value.length, end = t.selectionEnd ?? at;
    t.setRangeText(b.dataset.e, at, end, "end");
    $("#m-n").textContent = t.value.length;
    t.focus();
  };
  // The sender's name: the last one is kept on this phone, earlier ones are a tap away.
  let senders = [];
  try { senders = JSON.parse(localStorage.getItem("frame-senders") || "[]"); } catch (e) { /* private mode */ }
  if (!Array.isArray(senders)) senders = [];
  $("#m-f").value = senders[0] || "";
  const drawSenders = () => {
    const cur = $("#m-f").value.trim();
    $("#m-fc").innerHTML = senders.map(n => `<button type="button" class="chip ${n === cur ? "on" : ""}" data-name="${esc(n)}">${esc(n)}</button>`).join("");
  };
  drawSenders();
  $("#m-f").oninput = drawSenders;
  $("#m-fc").onclick = e => { const b = e.target.closest("[data-name]"); if (b) { $("#m-f").value = b.dataset.name; drawSenders(); } };
  const remember = name => {
    if (!name) return;
    senders = [name, ...senders.filter(n => n.toLowerCase() !== name.toLowerCase())].slice(0, 6);
    try { localStorage.setItem("frame-senders", JSON.stringify(senders)); } catch (e) { /* ignore */ }
    drawSenders();
  };
  const draw = async () => {
    const all = await api("GET", "/messages?scope=all"), now = Date.now();
    const live = m => !m.dismissed_at && new Date(m.expires_at) > now;
    const line = m => `<div class="item row" data-id="${m.id}"><span class="dot ${m.priority === "high" ? "bad" : ""}" title="${m.priority}"></span>
      <span class="grow">${esc(m.text)}<br><span class="muted small">${m.source ? esc(m.source) + " · " : ""}${m.created_at.slice(0, 16).replace("T", " ")} UTC · ${m.dismissed_at ? "dismissed" + (m.dismissed_by ? " on " + esc(m.dismissed_by) : "") : live(m) ? "until " + m.expires_at.slice(0, 16).replace("T", " ") : "expired"}</span></span>
      ${live(m) ? `<button class="ghost">Dismiss</button>` : ""}</div>`;
    $("#act").innerHTML = all.filter(live).map(line).join("") || `<p class="muted" style="margin:0">No messages on screen.</p>`;
    $("#log").innerHTML = all.filter(m => !live(m)).slice(0, 40).map(line).join("") || `<p class="muted" style="margin:0">Nothing yet.</p>`;
  };
  run(draw)();
  $("#mf").onsubmit = run(async e => {
    e.preventDefault();
    const mins = +$("#m-e").value;
    const from = $("#m-f").value.trim();
    await api("POST", "/messages", { text: $("#m-t").value, priority: $("#m-p").value, source: from,
      expires_at: mins ? new Date(Date.now() + mins * 60000).toISOString() : null });
    remember(from);
    $("#m-t").value = ""; $("#m-n").textContent = "0"; await draw();
  }, "On screen");
  $("#act").onclick = run(async e => { if (e.target.matches("button")) { await api("POST", `/messages/${e.target.closest(".item").dataset.id}/dismiss`); await draw(); } });
  $("#clear").onclick = run(async () => { if (confirm("Dismiss every message on screen?")) { await api("DELETE", "/messages"); await draw(); } });
}

// ---------------------------------------------------------------- Art
const ART_EDGE = 3840;   // the Frame's screen is 3840 x 2160; anything bigger is only weight
const INTERVALS = [[15, "15 minutes"], [30, "30 minutes"], [60, "1 hour"], [180, "3 hours"], [360, "6 hours"], [720, "12 hours"], [1440, "1 day"]];

const THUMB_EDGE = 480;  // the list's small copies: a few tens of KB instead of the full picture

// Auth'd image fetch (an <img src> cannot send the bearer token).
async function artBlob(id, kind = "file") {
  const r = await fetch(`/v1/art/${id}/${kind}`, { headers: { Authorization: "Bearer " + token } });
  if (!r.ok) throw new Error("image " + r.status);
  return r.blob();
}
// Draws a picture onto a canvas at most `edge` pixels a side and saves it as JPEG. That applies
// the phone's rotation, shrinks big photos so they upload fast, and leaves no camera or GPS data in.
async function shrink(file, edge, quality) {
  let bmp;
  try { bmp = await createImageBitmap(file, { imageOrientation: "from-image" }); }
  catch (e) {
    try { bmp = await createImageBitmap(file); } catch (e2) { throw new Error("That file could not be read as a picture. Try a JPEG or PNG."); }
  }
  const k = Math.min(1, edge / Math.max(bmp.width, bmp.height));
  const c = document.createElement("canvas");
  c.width = Math.max(1, Math.round(bmp.width * k)); c.height = Math.max(1, Math.round(bmp.height * k));
  const g = c.getContext("2d"); g.fillStyle = "#000"; g.fillRect(0, 0, c.width, c.height); g.drawImage(bmp, 0, 0, c.width, c.height);
  if (bmp.close) bmp.close();
  const blob = await new Promise(res => c.toBlob(res, "image/jpeg", quality));
  if (!blob) throw new Error("That picture could not be prepared.");
  return blob;
}
const prepareArt = file => shrink(file, ART_EDGE, 0.92);
// Stores the small copy of a picture; a failure only means the list shows the full picture.
async function saveThumb(id, picture) {
  try {
    const thumb = await shrink(picture, THUMB_EDGE, 0.8);
    await fetch(`/v1/art/${id}/thumb`, { method: "PUT", headers: { Authorization: "Bearer " + token, "Content-Type": "image/jpeg" }, body: thumb });
    return thumb;
  } catch (e) { return null; }
}

async function art() {
  const a = settings.art || { enabled: true, interval_minutes: 60, order: "in_turn" };
  const ivs = INTERVALS.some(([m]) => m === a.interval_minutes) ? INTERVALS : [...INTERVALS, [a.interval_minutes, a.interval_minutes + " minutes"]].sort((x, y) => x[0] - y[0]);
  $("#app").innerHTML = `<h1>Art</h1>
    <div class="card" data-nosave><h2>Add pictures</h2>
      <p class="muted small" style="margin-top:0">Pictures are shrunk to screen size on this phone and stored without camera or location data.</p>
      <label for="a-f">Choose photos (one or several)</label><input id="a-f" type="file" multiple accept="image/jpeg,image/png,image/*">
      <div id="a-prev" hidden>
        <div id="a-pend" class="artgrid" style="margin-top:12px;grid-template-columns:repeat(auto-fill,minmax(130px,1fr))"></div>
        <div class="row" style="margin-top:12px"><button class="primary" id="a-up">Add to the Frame</button><button class="ghost" id="a-no" type="button">Cancel</button></div>
      </div></div>
    <div class="card" data-nosave><h2>Where art shows</h2>
      <label class="check"><input type="radio" name="r-in" value="app" ${(a.show_in || "app") === "app" ? "checked" : ""}> In the FrameUp app</label>
      <p class="muted small" style="margin:2px 0 10px 28px">The app shows your pictures between briefings and stays on the TV. Reliable; uses more power than Art Mode.</p>
      <label class="check"><input type="radio" name="r-in" value="samsung" ${a.show_in === "samsung" ? "checked" : ""}> In Samsung's Art Mode</label>
      <p class="muted small" style="margin:2px 0 0 28px">The TV switches to its own Art Mode and your pictures are sent there. Not yet tried on a real TV.</p>
      <label for="r-mat" style="margin-top:14px">Mat round the picture (in the FrameUp app)</label>
      <p class="muted small" style="margin:0 0 6px">The window in the mat has one size for landscape, one for square and one for portrait pictures; each picture fills it, trimmed a little at the edges if its shape differs.</p>
      <select id="r-mat">${[["white", "White"], ["warm", "Warm white"], ["very_warm", "Very warm white"], ["grey", "Grey"], ["black", "Black"], ["none", "None: the picture fills the screen"]]
        .map(([v, t]) => `<option value="${v}" ${(a.mat || "white") === v ? "selected" : ""}>${t}</option>`).join("")}</select></div>
    <div class="card"><h2>Rotation</h2>
      <label class="check"><input type="checkbox" id="r-on" ${a.enabled ? "checked" : ""}> Change the picture on the Frame automatically</label>
      <div class="grid2"><div><label for="r-i">Change every</label><select id="r-i">${ivs.map(([m, t]) => `<option value="${m}" ${m === a.interval_minutes ? "selected" : ""}>${t}</option>`).join("")}</select></div>
        <div><label for="r-o">Order</label><select id="r-o"><option value="in_turn">In turn</option><option value="shuffle" ${a.order === "shuffle" ? "selected" : ""}>Shuffled</option></select></div></div>
      <p class="muted small">Only while the Frame shows art and nobody is watching something else.</p>
      <div class="row" style="margin-top:8px"><button class="primary" id="save">Save rotation</button></div></div>
    <div class="card"><h2>Your pictures</h2><div id="a-list" class="artgrid" data-nosave></div></div>`;
  // The photos chosen but not added yet: each prepared on this phone, with its own name.
  let pending = [];
  const drawPending = () => {
    $("#a-prev").hidden = !pending.length;
    $("#a-up").textContent = pending.length > 1 ? `Add ${pending.length} pictures to the Frame` : "Add to the Frame";
    $("#a-pend").innerHTML = pending.map((p, i) => `<figure class="art" data-i="${i}"><img src="${p.url}" alt="Preview of ${esc(p.name)}" width="160" height="90">
      <figcaption><label for="a-n${i}" class="small">Name</label><input id="a-n${i}" data-f="name" maxlength="80" autocomplete="off" value="${esc(p.name)}">
      ${p.error ? `<p class="small" role="alert" style="margin:6px 0 0;color:var(--amber)">${esc(p.error)}</p>` : ""}
      <button class="ghost" data-a="drop" type="button" style="margin-top:6px">Leave out</button></figcaption></figure>`).join("");
  };
  const dropPending = i => { URL.revokeObjectURL(pending[i].url); pending.splice(i, 1); };
  const clearPrev = () => { while (pending.length) dropPending(0); $("#a-f").value = ""; drawPending(); };
  $("#a-f").onchange = run(async () => {
    const files = [...$("#a-f").files]; $("#a-f").value = "";
    if (!files.length) return;
    const unreadable = [];
    for (let i = 0; i < files.length; i++) {   // one at a time: big photos take a lot of memory
      toast(files.length > 1 ? `Preparing ${i + 1} of ${files.length}…` : "Preparing…");
      try {
        const blob = await prepareArt(files[i]);
        pending.push({ blob, url: URL.createObjectURL(blob), name: files[i].name.replace(/\.[^.]*$/, "").slice(0, 80), error: "" });
      } catch (e) { unreadable.push(files[i].name); }
    }
    drawPending();
    if (unreadable.length) throw new Error(`Could not read ${unreadable.join(", ")} as a picture. Try a JPEG or PNG.`);
    $("#toast").className = "";
  });
  $("#a-pend").addEventListener("input", e => {
    const f = e.target.closest("[data-f=name]"); if (f) pending[+f.closest("[data-i]").dataset.i].name = f.value;
  });
  $("#a-pend").onclick = e => {
    const b = e.target.closest("[data-a=drop]"); if (!b) return;
    dropPending(+b.closest("[data-i]").dataset.i); drawPending();
  };
  $("#a-no").onclick = clearPrev;
  $("#a-up").onclick = run(async () => {
    if (!pending.length) return;
    const total = pending.length;
    let added = 0;
    $("#a-up").disabled = true; $("#a-f").disabled = true;
    try {
      for (const p of [...pending]) {   // one request per picture, in turn
        toast(total > 1 ? `Adding ${added + 1} of ${total}…` : "Adding…");
        p.error = "";
        let r;
        try {
          r = await fetch("/v1/art?name=" + encodeURIComponent(p.name.trim()), {
            method: "POST", headers: { Authorization: "Bearer " + token, "Content-Type": p.blob.type }, body: p.blob });
        } catch (e) {
          throw new Error(added ? `Could not reach the server. ${added} of ${total} added; the rest are still here.` : "Could not reach the server, so nothing was added.");
        }
        if (r.status === 401 || r.status === 403) { signOut(); throw new Error("Sign in again"); }
        let detail = "HTTP " + r.status;
        if (!r.ok) { try { detail = (await r.json()).detail || detail; } catch (e) { /* not JSON */ } }
        if (r.status === 409) throw new Error(`${added} of ${total} added. ${detail}.`);   // the store is full
        if (!r.ok) { p.error = detail; continue; }
        await saveThumb((await r.json()).id, p.blob);
        dropPending(pending.indexOf(p)); added++;
      }
    } finally {
      $("#a-up").disabled = false; $("#a-f").disabled = false; drawPending();
      if (added) await draw();
    }
    if (pending.length) throw new Error(`${added} of ${total} added. The ones still shown could not be added.`);
  }, "Added");
  $("#r-mat").onchange = run(async () => {
    settings.art = { ...settings.art, mat: $("#r-mat").value };
    await saveSettings("Mat saved. The TV shows it within a minute.");
  });
  document.querySelectorAll("input[name=r-in]").forEach(r => r.onchange = run(async () => {
    settings.art = { ...settings.art, show_in: r.value };
    await saveSettings(r.value === "app" ? "Art now shows in the FrameUp app" : "Art now shows in Samsung's Art Mode");
  }));
  $("#save").onclick = run(async () => {
    settings.art = { ...settings.art, enabled: $("#r-on").checked, interval_minutes: +$("#r-i").value, order: $("#r-o").value };
    await saveSettings("Rotation saved");
  });
  const urls = [];
  const draw = async () => {
    const list = await api("GET", "/art");
    urls.splice(0).forEach(u => URL.revokeObjectURL(u));
    $("#a-list").innerHTML = list.map(p => `<figure class="art" data-id="${p.id}"><img alt="${esc(p.name)}" width="160" height="90">
      <figcaption><span class="small">${esc(p.name)}</span>
      <label class="check small"><input type="checkbox" data-a="rot" ${p.in_rotation ? "checked" : ""}> In rotation</label>
      <button class="ghost" data-a="del">Remove</button></figcaption></figure>`).join("")
      || `<p class="muted" style="margin:0">No pictures yet.</p>`;
    // Small copies; a picture added before they existed gets one made here, once.
    for (const p of list) {
      try {
        let blob = p.has_thumb ? await artBlob(p.id, "thumb").catch(() => null) : null;
        if (!blob) { const full = await artBlob(p.id); blob = (await saveThumb(p.id, full)) || full; }
        const u = URL.createObjectURL(blob); urls.push(u);
        const im = $(`[data-id="${p.id}"] img`); if (im) im.src = u;
      } catch (e) { /* the picture stays blank; the next visit tries again */ }
    }
  };
  $("#a-list").onclick = run(async e => {
    const b = e.target.closest("[data-a]"); if (!b) return;
    const id = b.closest(".art").dataset.id;
    if (b.dataset.a === "rot") await api("PATCH", "/art/" + id, { in_rotation: b.checked });
    else if (b.dataset.a === "del" && confirm("Remove this picture? It cannot be brought back.")) { await api("DELETE", "/art/" + id); await draw(); }
  });
  run(draw)();
}

// ---------------------------------------------------------------- Settings
// The dashboard's colour themes (dashboard/style.css), shown as swatches.
const THEMES = [
  { id: "warm", name: "Walnut", note: "Warm dark, the default", bg: "#14120e", band: "#2c271f", text: "#f0e7d7", accent: "#e88d63" },
  { id: "ink", name: "Ink", note: "Cool charcoal", bg: "#101317", band: "#242a32", text: "#e6eaed", accent: "#e8976c" },
  { id: "sage", name: "Sage", note: "Deep green, for plants and wood", bg: "#12150f", band: "#262b22", text: "#ebecdd", accent: "#e8a06a" },
  { id: "midnight", name: "Midnight", note: "Navy, for blue and grey rooms", bg: "#0d1220", band: "#1f2a45", text: "#e8ecf4", accent: "#f0a868" },
  { id: "plum", name: "Plum", note: "Aubergine, for rich colours", bg: "#171117", band: "#30242f", text: "#f1e6ec", accent: "#e99a7a" },
  { id: "clay", name: "Terracotta", note: "Earthy red-brown", bg: "#1b1210", band: "#372520", text: "#f4e5da", accent: "#f09a6b" },
  { id: "linen", name: "Linen", note: "Light and warm, for bright rooms", bg: "#efe8dc", band: "#d8ccb8", text: "#2b241c", accent: "#b4532a" },
  { id: "stone", name: "Stone", note: "Light grey, for white walls", bg: "#e4e5e1", band: "#c9ccc6", text: "#22262a", accent: "#b04c2c" },
];
async function settingsTab() {
  const s = settings;
  $("#app").innerHTML = `<h1>Settings</h1>
    <div class="card"><h2>Display</h2>
      <div class="grid2"><div><label for="lang">Language on the TV</label><select id="lang"><option value="en">English</option><option value="de" ${s.language === "de" ? "selected" : ""}>Deutsch</option></select></div>
        <div><label for="clk">Clock</label><select id="clk"><option value="24h">24 hour</option><option value="12h" ${s.clock === "12h" ? "selected" : ""}>12 hour</option></select></div>
        <div><label for="stale">Mark data as old after (min)</label><input id="stale" type="number" min="1" style="width:100%" value="${s.stale_minutes}"></div>
        <div><label for="fall">Return to art without data after (min)</label><input id="fall" type="number" min="1" style="width:100%" value="${s.art_fallback_minutes}"></div>
        <div><label for="bd">Show the briefing as</label><select id="bd"><option value="app">The dashboard app</option><option value="art" ${s.briefing_display === "art" ? "selected" : ""}>A picture in Art Mode</option></select></div>
        <div><label for="push">Least time between picture uploads (min)</label><input id="push" type="number" min="1" max="1440" style="width:100%" value="${s.art_push_minutes}"></div></div>
      <p class="muted small" style="margin-top:6px">The app is the default. A picture keeps the TV in Art Mode but uploads are slow and rely on Samsung's unofficial art interface (not yet tried on a real TV).</p>
      <label id="thm-l">Colours on the TV</label>
      <div class="themes" id="thm" role="radiogroup" aria-labelledby="thm-l">${THEMES.map(th => `<button type="button" class="theme" role="radio" data-t="${th.id}" aria-checked="${s.theme === th.id}">
        <div class="sw" style="background:${th.bg};color:${th.text}"><span class="ring" style="border-color:${th.band};--hand:${th.accent}"></span><span class="t">07:30</span></div>
        <div class="nm">${th.name}<span>${th.note}</span></div></button>`).join("")}</div>
      <div class="row" style="margin-top:14px"><button class="primary" id="save">Save display</button></div></div>
    <div class="card"><h2>Tokens</h2><p class="muted small" style="margin-top:0">Each device gets its own token, limited to its own endpoints. Rotating one cuts that device off until you give it the new token.</p><div id="toks"></div></div>
    <div class="card"><h2>Post from an agent</h2><pre class="token" id="curl" style="white-space:pre-wrap;margin:0"></pre></div>
    <div class="card"><button id="out">Sign out of this device</button></div>`;
  let theme = s.theme;
  $("#thm").onclick = e => {
    const b = e.target.closest(".theme"); if (!b) return;
    theme = b.dataset.t;
    $("#thm").querySelectorAll(".theme").forEach(x => x.setAttribute("aria-checked", x === b));
  };
  $("#save").onclick = run(async () => {
    Object.assign(s, { language: $("#lang").value, clock: $("#clk").value, theme, stale_minutes: +$("#stale").value, art_fallback_minutes: +$("#fall").value, briefing_display: $("#bd").value, art_push_minutes: +$("#push").value });
    await saveSettings("Display saved");
  });
  $("#out").onclick = signOut;
  const NOTE = { admin: "This control app", tv: "Dashboard app on the TV", controller: "Controller at home", agent: "Agents and scripts" };
  const draw = async () => {
    const t = await api("GET", "/tokens");
    $("#toks").innerHTML = Object.keys(NOTE).map(r => `<div class="item" data-r="${r}"><div class="row"><span class="grow"><b>${r}</b> <span class="muted small">${NOTE[r]}</span></span>
      <button class="ghost" data-a="show">Show</button><button class="ghost" data-a="copy">Copy</button><button class="ghost" data-a="rot">Rotate</button></div>
      <div class="token" hidden>${esc(t[r])}</div></div>`).join("");
    $("#curl").textContent = `curl -X POST ${location.origin}/v1/messages \\\n  -H "Authorization: Bearer <agent token>" \\\n  -H "Content-Type: application/json" \\\n  -d '{"text": "Pick up the dry cleaning before 18:00.", "priority": "normal"}'`;
    $("#toks").onclick = run(async e => {
      const b = e.target.closest("button"); if (!b) return; const item = b.closest(".item"), r = item.dataset.r;
      if (b.dataset.a === "show") { const box = $(".token", item); box.hidden = !box.hidden; b.textContent = box.hidden ? "Show" : "Hide"; }
      else if (b.dataset.a === "copy") { await navigator.clipboard.writeText(t[r]); toast("Copied"); }
      else if (confirm(`Rotate the ${r} token? The old one stops working at once.`)) {
        const fresh = await api("POST", `/tokens/${r}/rotate`);
        if (r === "admin") { token = fresh.admin; try { localStorage.setItem("frame-admin-token", token); } catch (e2) { /* ignore */ } }
        await draw(); toast("Rotated");
      }
    });
  };
  run(draw)();
}

token ? start() : signIn();
