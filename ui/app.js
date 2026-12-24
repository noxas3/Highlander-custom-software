/*
  The touchscreen's brain.

  1. Opens a WebSocket to the head unit program on the Pi.
  2. Every time the Pi sends the latest state, render() updates the screen.
  3. Every tap sends a small command back, e.g.
       {cmd: "climate.set", name: "fan", value: 4}
  The page never changes anything by itself. It always waits for the Pi to
  confirm, so what you see is what the car is really doing.
*/

"use strict";

let state = {};       // the latest state from the Pi
let socket = null;

// Shortcut: find an element by its id
const $ = (id) => document.getElementById(id);

// ----------------------------------------------------------------- connection
function connect() {
  socket = new WebSocket(`ws://${location.host}/ws`);
  socket.onmessage = (event) => {
    state = keepLists(JSON.parse(event.data), state);
    render();
  };
  // If the connection drops (e.g. the program restarts), try again in 1 s
  socket.onclose = () => setTimeout(connect, 1000);
}

// Long lists (songs, contacts) are only sent when they change. An update
// without one means "same as before", so carry the old one over.
// Keep in step with BIG_LISTS in hamish/server.py.
function keepLists(next, old) {
  for (const [section, key] of [["music", "library"], ["phone", "contacts"]]) {
    if (next[section] && !(key in next[section]) && old[section]) next[section][key] = old[section][key];
  }
  return next;
}

// Crash watchdog: tell the program every 5 s that this page is alive. If
// the page freezes the pings stop, and the program restarts the browser.
setInterval(() => send({ cmd: "ui.ping" }), 5000);

function send(command) {
  if (socket && socket.readyState === WebSocket.OPEN) {
    socket.send(JSON.stringify(command));
  }
}

// ------------------------------------------------------------------ helpers
const fmtTime = (s) => {
  s = Math.max(0, Math.floor(s || 0));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
};
const num = (v, digits = 0) => (v === undefined || v === null ? "--" : Number(v).toFixed(digits));
const MODES = ["face", "bilevel", "feet", "feet_defrost", "defrost"];
const MODE_LABELS = { face: "FACE", bilevel: "FACE+FEET", feet: "FEET", feet_defrost: "FEET+DEF", defrost: "DEFROST" };

// Which main view should be showing? The camera always wins while reversing.
function currentView() {
  if (state.camera && state.camera.active) return "camera";
  return (state.ui && state.ui.view) || "music";
}

// =================================================================== render
function render() {
  const car = state.car || {};
  const climate = state.climate || {};
  const music = state.music || {};
  const codes = state.codes || {};
  const ui = state.ui || {};

  document.body.classList.toggle("sim", !!ui.simulate);
  $("simbar").classList.toggle("hidden", !ui.simulate);
  // the bar can wrap to two rows: tell the CSS how tall it is right now
  if (ui.simulate) document.body.style.setProperty("--sim-h", `${$("simbar").offsetHeight}px`);
  for (const b of document.querySelectorAll("#simbar [data-style]")) {
    b.classList.toggle("on", b.dataset.style === (ui.sim_drive || "loop"));
  }
  // Trailer buttons stay lit while they're on (stalk, hazards, brake, broken wire)
  const simOn = { "sim-signal-left": ui.sim_signal === "left", "sim-signal-right": ui.sim_signal === "right",
                  "sim-hazard": !!ui.sim_hazard, "sim-brake": !!ui.sim_brake, "sim-trailer-fault": !!ui.sim_trailer_fault };
  for (const [id, on] of Object.entries(simOn)) $(id).classList.toggle("on", on);

  // ---- which view is visible
  const view = currentView();
  for (const el of document.querySelectorAll(".view")) {
    el.classList.toggle("active", el.id === `view-${view}`);
  }
  for (const btn of document.querySelectorAll("[data-view]")) {
    btn.classList.toggle("active", btn.dataset.view === view);
  }
  // Only stream camera video while it's on screen (saves the Pi's CPU)
  const img = $("camera-img");
  if (view === "camera" && !img.dataset.live) {
    img.src = "/camera.mjpg?" + Date.now();
    img.dataset.live = "1";
  } else if (view !== "camera" && img.dataset.live) {
    img.removeAttribute("src");
    delete img.dataset.live;
  }
  renderCamera();
  renderBrightness();
  $("camera-label").textContent = state.camera && state.camera.reason === "reverse" ? "REVERSE" : "REAR CAMERA";

  // ---- CarPlay placeholder text
  const cp = state.carplay || {};
  $("carplay-title").textContent = cp.available ? "Waiting for iPhone" : "CarPlay (simulator)";
  $("carplay-sub").textContent = cp.available
    ? "CarPlay connects wirelessly when you get in."
    : "Press \"iPhone CarPlay\" on the simulator bar to pretend a phone connected.";
  renderCarplayFull(cp);

  // ---- status panel
  // Speed/rpm come from OBD; if OBD has no fresh value (offline, or that
  // one reading failed: the OBD service then sends null, never an old
  // number) but the car's own broadcasts are heard (hamish/canbus), use
  // those instead. null = nothing fresh anywhere, shown as "--".
  // A real 0 (parked, engine off) is a number, so it still shows as 0.
  const bus = state.bus || {};
  const fresh = (obdValue, busValue) =>
    car.online && obdValue != null ? obdValue : bus.seen && busValue != null ? busValue : null;
  const speedNow = fresh(car.speed_mph, bus.speed_mph);
  const rpmNow = fresh(car.rpm, bus.rpm);
  $("speed").textContent = speedNow == null ? "--" : Math.round(speedNow);
  $("cp-speed").textContent = $("speed").textContent;   // full-screen CarPlay strip
  // Simulator bar: light up the Headlights button while the pretend lights are on
  if ($("sim-lights")) $("sim-lights").classList.toggle("on", !!(state.io && state.io.lights));
  // ...and the Key and Reverse buttons while the pretend key is on / in reverse
  if ($("sim-key")) $("sim-key").classList.toggle("on", !!(state.io && state.io.acc));
  if ($("sim-reverse")) $("sim-reverse").classList.toggle("on", !!(state.io && state.io.reverse));
  // (browser preview only) the Door button while a pretend door is open
  if ($("sim-door")) $("sim-door").classList.toggle("on", !!(state.bus && (state.bus.doors_open || []).length));
  $("gear").innerHTML = gearHtml(bus);
  renderCarPic(bus);
  $("rpm-fill").style.width = `${Math.min(100, ((rpmNow || 0) / 6500) * 100)}%`;
  $("rpm-label").textContent = rpmNow == null ? "-- rpm" : `${Math.round(rpmNow).toLocaleString()} rpm`;
  const fuel = state.fuel || {};
  renderPanel(state.settings || {});

  const stored = codes.stored || [];
  const light = $("engine-light");
  // Only shown when there's something to say (Trae: no codes = show nothing)
  const problem = !!codes.mil || stored.length > 0;
  light.classList.toggle("on", problem);
  light.classList.toggle("hidden", !problem);
  light.textContent = stored.length
    ? `Check engine: ${stored.map((c) => c.code).join(", ")}`
    : "Check engine light is on";

  const warnings = [];
  if (!car.online) warnings.push("OBD offline: no data from the car");
  if (climate.enabled) {
    if (!climate.link) warnings.push("Climate offline: use the backup panel");
    if (climate.bypass) warnings.push("Climate board in bypass (factory panel in control)");
  } else if (!climate.link) {
    // With climate set aside, the Pico still reports the key and reverse gear
    warnings.push("Pico offline: no reverse or key-off signal");
  }
  // Range already has the hidden reserve taken off. Never mention it on screen
  // (Trae): drivers should treat 0 mi as empty, not as "20 more miles".
  if (car.online && fuel.range_miles != null && fuel.range_miles <= 30) {
    warnings.push(fuel.range_miles === 0
      ? "Low fuel: fill up now"
      : `Low fuel: ${fuel.range_miles} mi left`);
  }
  // Live warnings the driver has already acknowledged stay listed here,
  // quietly, for as long as the problem lasts (hamish/alerts.py)
  const alerts = state.alerts || {};
  for (const a of alerts.active || []) {
    if (a.acked) warnings.push(`${escapeHtml(a.title)}: ${escapeHtml(a.detail)}`);
  }
  $("warnings").innerHTML = warnings.map((w) => `<div>${w}</div>`).join("");
  renderAlerts(alerts);

  renderClimate(climate);
  renderMusic(music);
  renderPhone(state.phone || {});
  renderCall(state.phone || {});
  renderCar(car, codes);
  renderFuel(fuel, car.online);
  renderTrailer(state.trailer || {});
  renderNas(state.nas || {});
  renderWifi(state.wifi || {});
  renderGps(state.gps || {});
  renderPower(state.power || {});
  renderUpdate(state.update || {});
  renderWheel(state.wheel || {});
  renderSettings(state.settings || {});
  checkSplash();
}

// ------------------------------------------------------------ live warnings
// hamish/alerts.py decides what's wrong; this draws it and chimes.
//   * new warnings: a banner at the top of the status panel (always visible,
//     even next to CarPlay), each with an X to acknowledge it
//   * "danger" (engine overheating): a red full-screen card with OK. Never
//     over the reversing camera; CarPlay steps aside for it (app.py).
//   * a chime when a warning first appears; red ones repeat every 15 s
//     until OK is tapped.
const chimed = new Set();    // warnings already chimed for (by id)
let lastDangerChime = 0;
const alertsShown = new Set();   // warnings that already slid in once (by id)
function renderAlerts(alerts) {
  const loud = (alerts.active || []).filter((a) => !a.acked);
  // Room for two banners; on a short screen (like the 7 inch test screen) only
  // one, so the speed and readings stay in view. The rest wait as "+N more".
  const room = window.innerHeight < 600 ? 1 : 2;
  const bannerHtml = loud.slice(0, room).map((a) =>
    // "fresh" (slide-in) only the first time a warning shows, so a redraw
    // for a changed reading doesn't make it jump again
    `<div class="alert ${a.level} ${alertsShown.has(a.id) ? "" : "fresh"}">
       <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 2 1 21h22L12 2zm0 6 .9 7h-1.8L12 8zm0 9.2a1.3 1.3 0 1 1 0 2.6 1.3 1.3 0 0 1 0-2.6z"/></svg>
       <span><b>${escapeHtml(a.title)}</b>${escapeHtml(a.detail)}</span>
       <button data-ack="${escapeHtml(a.id)}" aria-label="Got it">✕</button>
     </div>`).join("")
    + (loud.length > room ? `<div class="alert more">+${loud.length - room} more</div>` : "");
  // Only redraw the banner when a warning actually changes. Redrawing it on
  // every update (several times a second) replayed its slide-in animation
  // each time, so it blinked, and made the X button hard to tap.
  if ($("alert-banner").dataset.html !== bannerHtml) {
    $("alert-banner").innerHTML = bannerHtml;
    $("alert-banner").dataset.html = bannerHtml;
  }
  for (const a of loud.slice(0, room)) alertsShown.add(a.id);

  // Red card: the newest unacknowledged danger warning, unless reversing
  const danger = loud.find((a) => a.level === "danger");
  const reversing = !!(state.camera && state.camera.active);
  $("danger-take").classList.toggle("hidden", !danger || reversing);
  if (danger) {
    $("danger-title").textContent = danger.title;
    $("danger-detail").textContent = danger.detail;
    $("danger-ok").dataset.ack = danger.id;
  }

  // Chime for anything new; keep nagging every 15 s while a red one is unacknowledged
  for (const a of loud) {
    if (!chimed.has(a.id)) { chimed.add(a.id); chime(a.level); }
  }
  for (const id of [...chimed]) {
    if (!(alerts.active || []).some((a) => a.id === id)) chimed.delete(id);   // gone: may chime again next time
  }
  if (danger && Date.now() - lastDangerChime > 15000) { lastDangerChime = Date.now(); chime("danger"); }
}

// A short chime made in the browser (no sound files needed): two soft notes
// for a warning, three sharper ones for danger. Quietly does nothing if the
// browser won't play sound yet.
let audioCtx = null;
function chime(level) {
  try {
    audioCtx = audioCtx || new (window.AudioContext || window.webkitAudioContext)();
    if (audioCtx.state === "suspended") audioCtx.resume();   // browser paused sound until a tap
    const notes = level === "danger" ? [880, 660, 880] : [660, 880];
    notes.forEach((freq, i) => {
      const osc = audioCtx.createOscillator(), gain = audioCtx.createGain();
      const start = audioCtx.currentTime + i * 0.22;
      osc.frequency.value = freq;
      osc.type = level === "danger" ? "square" : "sine";
      gain.gain.setValueAtTime(0.0001, start);
      gain.gain.exponentialRampToValueAtTime(level === "danger" ? 0.25 : 0.18, start + 0.02);
      gain.gain.exponentialRampToValueAtTime(0.0001, start + 0.2);
      osc.connect(gain).connect(audioCtx.destination);
      osc.start(start);
      osc.stop(start + 0.21);
    });
  } catch (err) { /* no sound available: the banner still shows */ }
}

function renderClimate(c) {
  // Climate controls are set aside unless switched on in the settings
  // ([climate] enabled = true). Hidden, not deleted, so they can come back.
  $("climate").classList.toggle("hidden", !c.enabled);
  // The bottom bar can't fit climate AND volume on a 1280 px screen, so with
  // climate switched on, the volume control moves up into the status panel.
  const volHome = c.enabled ? $("status") : $("bar");
  if ($("volume").parentElement !== volHome) volHome.appendChild($("volume"));
  $("climate").classList.toggle("offline", !c.link);
  // AUTO: show the target temperature. Manual: show the blend knob position.
  if (c.auto) {
    $("temp-display").innerHTML = `${num(c.setpoint_f)}°<small>AUTO target</small>`;
  } else {
    const blend = c.blend ?? 50;
    const label = blend <= 0 ? "LO" : blend >= 100 ? "HI" : `${blend}%`;
    $("temp-display").innerHTML = `${label}<small>warmth</small>`;
  }
  // Fan: 7 bars like the factory knob, lit up to the current speed
  const bars = [];
  for (let i = 1; i <= 7; i++) {
    bars.push(`<i class="${i <= (c.fan || 0) ? "on" : ""}" style="height:${20 + i * 11}%"></i>`);
  }
  $("fan-bars").innerHTML = bars.join("");

  $("btn-auto").classList.toggle("on", !!c.auto);
  $("btn-ac").classList.toggle("on", !!c.ac);
  $("btn-defrost").classList.toggle("on", c.mode === "defrost");
  $("btn-rdef").classList.toggle("on", !!c.rear_defrost);
  $("btn-recirc").classList.toggle("on", !!c.recirc);
  $("btn-mode").textContent = MODE_LABELS[c.mode] || "MODE";
  renderClimateView(c);
}

// ------------------------------------------------------------ climate dial
// The big climate screen (view "climate"): a round dial styled after the
// thermostat on TrailCurrent's Fireside display (MIT licence), plus big tiles.
// The dial is a 270 degree arc, open at the bottom like a car's temperature knob.
//   AUTO on : the dial sets the target cabin temperature, 60-85 F.
//   AUTO off: the dial is the factory warmth knob (blend door), 0-100 %.
const DIAL = { cx: 100, cy: 100, r: 84, start: 135, sweep: 270 };  // angles: 0 = 3 o'clock, clockwise
let dialDrag = null;   // while a finger is on the dial: { value, lastSent }

// The range and step of what the dial controls right now
function dialRange(c) {
  return c.auto ? { min: 60, max: 85, step: 1 } : { min: 0, max: 100, step: 5 };
}

// Point on the dial's circle at an angle (degrees, clockwise from 3 o'clock)
function dialPoint(deg, r = DIAL.r) {
  const rad = (deg * Math.PI) / 180;
  return [DIAL.cx + r * Math.cos(rad), DIAL.cy + r * Math.sin(rad)];
}

// SVG path for the arc from the start of the dial to "fraction" (0..1) of the way round
function dialArc(fraction) {
  const end = DIAL.start + DIAL.sweep * Math.max(0.001, Math.min(1, fraction));
  const [x1, y1] = dialPoint(DIAL.start), [x2, y2] = dialPoint(end);
  const large = end - DIAL.start > 180 ? 1 : 0;
  return `M ${x1.toFixed(1)} ${y1.toFixed(1)} A ${DIAL.r} ${DIAL.r} 0 ${large} 1 ${x2.toFixed(1)} ${y2.toFixed(1)}`;
}

// Colour along the dial: cool blue at the cold end, a soft grey in the
// middle, warm orange-red at the hot end (a straight blue-to-red blend
// would turn purple in the middle, which doesn't read as a temperature)
function dialColour(fraction) {
  const cool = [62, 139, 255], middle = [160, 164, 170], warm = [244, 96, 54];
  const [from, to, f] = fraction < 0.5 ? [cool, middle, fraction * 2] : [middle, warm, (fraction - 0.5) * 2];
  const mix = from.map((v, i) => Math.round(v + (to[i] - v) * f));
  return `rgb(${mix.join(",")})`;
}

// Words for a value: "72°" in AUTO; "LO", "50%" or "HI" for the warmth knob
function dialText(c, value) {
  if (c.auto) return `${Math.round(value)}°`;
  return value <= 0 ? "LO" : value >= 100 ? "HI" : `${Math.round(value)}%`;
}

// Draw the dial for a value (used both from the car's state and while dragging)
function drawDial(c, value) {
  const { min, max } = dialRange(c);
  const fraction = (value - min) / (max - min);
  $("clim-track").setAttribute("d", dialArc(1));
  $("clim-fill").setAttribute("d", dialArc(fraction));
  $("clim-fill").style.stroke = dialColour(fraction);
  const [kx, ky] = dialPoint(DIAL.start + DIAL.sweep * Math.max(0, Math.min(1, fraction)));
  $("clim-knob").setAttribute("cx", kx.toFixed(1));
  $("clim-knob").setAttribute("cy", ky.toFixed(1));
  $("clim-value").textContent = dialText(c, value);
}

// Simple line icons for the tiles (24x24, drawn with strokes)
const CLIM_ICONS = {
  auto: '<text x="12" y="16" text-anchor="middle" font-size="9" font-weight="700" fill="currentColor" stroke="none">AUTO</text>',
  ac: '<path d="M12 2v20M3.3 7l17.4 10M3.3 17l17.4-10M9 4l3 3 3-3M9 20l3-3 3 3"/>',
  recirc: '<path d="M5 15c0-6 14-6 14 0"/><path d="M17 11l2 4 3-3"/><path d="M3 18h18"/>',
  defrost: '<path d="M4 16c3-6 13-6 16 0"/><path d="M9 6v5M12 4v6M15 6v5"/>',
  rear_defrost: '<rect x="4" y="6" width="16" height="11" rx="2"/><path d="M8 9v5M12 9v5M16 9v5"/>',
  // Vent modes: a seated person with arrows to the face and/or the feet
  face: '<circle cx="15" cy="5" r="2.2"/><path d="M15 8v6h-5v7"/><path d="M2 7h8M7 4.5 10 7 7 9.5"/>',
  bilevel: '<circle cx="15" cy="5" r="2.2"/><path d="M15 8v6h-5v7"/><path d="M2 7h8M7 4.5 10 7 7 9.5"/><path d="M2 19h5M5 17l2 2-2 2"/>',
  feet: '<circle cx="15" cy="5" r="2.2"/><path d="M15 8v6h-5v7"/><path d="M2 19h5M5 17l2 2-2 2"/>',
  feet_defrost: '<path d="M2 9c3-5 9-5 12 0"/><path d="M5 4v3M8 3v3M11 4v3"/><path d="M2 19h8M7 16.5l3 2.5-3 2.5"/><circle cx="19" cy="11" r="2"/><path d="M19 14v4h-4"/>',
  // Flame under the dial's number when it's set warm (like Fireside's heating flame)
  flame: '<path d="M12 22a6 6 0 0 0 6-6c0-4-3-6-4-10-2 2-3 4-3 6-1-1-2-2-2-3-2 2-3 4-3 7a6 6 0 0 0 6 6z"/>',
};

// The tiles: [what it controls, label, is it on?]
function climateTiles(c) {
  return [
    ["auto", "Auto", !!c.auto],
    ["ac", "A/C", !!c.ac],
    ["recirc", "Recirculate", !!c.recirc],
    ["face", "Face", c.mode === "face"],
    ["bilevel", "Face + feet", c.mode === "bilevel"],
    ["feet", "Feet", c.mode === "feet"],
    ["feet_defrost", "Feet + defrost", c.mode === "feet_defrost"],
    ["defrost", "Defrost", c.mode === "defrost"],
    ["rear_defrost", "Rear defrost", !!c.rear_defrost],
  ];
}

let climTilesKey = "";  // only rebuild the tiles when something on them changed
function renderClimateView(c) {
  const car = state.car || {};
  // Show a note instead of controls if the climate add-on is switched off
  $("clim-off-note").classList.toggle("hidden", !!c.enabled);
  $("view-climate").classList.toggle("off", !c.enabled);
  $("view-climate").classList.toggle("offline", !!c.enabled && !c.link);

  // Inside / outside temperatures, like the outside temperature on Fireside
  $("clim-temps").innerHTML =
    `<span>Inside <b>${num(c.cabin_f)}°</b></span><span>Outside <b>${num(car.ambient_f)}°</b></span>`;
  $("clim-cabin").textContent = c.auto ? `Inside now ${num(c.cabin_f)}°` : "";
  $("clim-label").textContent = c.auto ? "AUTO target" : "warmth";
  // Little picture under the number: snowflake with A/C on, flame when set warm
  const { min, max } = dialRange(c);
  const value = c.auto ? (c.setpoint_f ?? 72) : (c.blend ?? 50);
  const warm = (value - min) / (max - min) > 0.6;
  // (drawn as SVG, not emoji: the Pi may not have a colour emoji font)
  const icon = c.ac ? "cool" : warm ? "warm" : "";
  if ($("clim-icon").dataset.icon !== icon) {
    $("clim-icon").dataset.icon = icon;
    $("clim-icon").className = "clim-icon " + icon;
    $("clim-icon").innerHTML = icon
      ? `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">${CLIM_ICONS[icon === "cool" ? "ac" : "flame"]}</svg>`
      : "";
  }
  // While a finger is on the dial, the dial shows the finger, not the car
  if (!dialDrag) drawDial(c, value);

  // Fan bars: same 7 steps as the bar at the bottom, just bigger
  const bars = [];
  for (let i = 1; i <= 7; i++) bars.push(`<i class="${i <= (c.fan || 0) ? "on" : ""}" style="height:${22 + i * 11}%"></i>`);
  const barsHtml = bars.join("");
  if ($("clim-fan-bars").innerHTML !== barsHtml) $("clim-fan-bars").innerHTML = barsHtml;

  const tiles = climateTiles(c);
  const key = JSON.stringify(tiles);
  if (key !== climTilesKey) {
    climTilesKey = key;
    $("clim-tiles").innerHTML = tiles.map(([id, label, on]) =>
      `<button data-clim="${id}" class="${on ? "on" : ""}">
         <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">${CLIM_ICONS[id]}</svg>
         <span>${label}</span></button>`).join("");
  }
}

// A tile was tapped: send the same commands the small climate bar sends
function climateTileTapped(id) {
  const c = state.climate || {};
  if (id === "auto") send({ cmd: "climate.auto", on: !c.auto });
  else if (id === "ac") send({ cmd: "climate.set", name: "ac", value: !c.ac });
  else if (id === "recirc") send({ cmd: "climate.set", name: "recirc", value: !c.recirc });
  else if (id === "rear_defrost") send({ cmd: "climate.set", name: "rear_defrost", value: !c.rear_defrost });
  else if (id === "defrost") send({ cmd: "climate.defrost" });   // the Pico's defrost does its own extras
  else if (MODES.includes(id)) send({ cmd: "climate.set", name: "mode", value: id });
}

// Dragging round the dial. The finger's angle from the centre picks the value.
// Sends at most every 250 ms while dragging, and once more on lift-off.
function dialValueAt(event) {
  const c = state.climate || {};
  const box = $("clim-dial").getBoundingClientRect();
  const x = ((event.clientX - box.left) / box.width) * 200, y = ((event.clientY - box.top) / box.height) * 200;
  let deg = (Math.atan2(y - DIAL.cy, x - DIAL.cx) * 180) / Math.PI;  // -180..180, 0 = 3 o'clock
  let along = (deg - DIAL.start + 720) % 360;                         // degrees past the dial's start
  // In the gap at the bottom of the dial: snap to whichever end is closer
  if (along > DIAL.sweep) along = along < DIAL.sweep + (360 - DIAL.sweep) / 2 ? DIAL.sweep : 0;
  const { min, max, step } = dialRange(c);
  const raw = min + (along / DIAL.sweep) * (max - min);
  return Math.max(min, Math.min(max, Math.round(raw / step) * step));
}
function sendDialValue(value) {
  const c = state.climate || {};
  if (c.auto) send({ cmd: "climate.setpoint", value });
  else send({ cmd: "climate.set", name: "blend", value });
}
$("clim-dial").addEventListener("pointerdown", (event) => {
  const c = state.climate || {};
  if (!c.enabled || !c.link) return;           // nothing to control
  $("clim-dial").setPointerCapture(event.pointerId);
  dialDrag = { value: dialValueAt(event), lastSent: 0 };
  drawDial(c, dialDrag.value);
});
$("clim-dial").addEventListener("pointermove", (event) => {
  if (!dialDrag) return;
  dialDrag.value = dialValueAt(event);
  drawDial(state.climate || {}, dialDrag.value);
  const now = Date.now();
  if (now - dialDrag.lastSent > 250) { dialDrag.lastSent = now; sendDialValue(dialDrag.value); }
});
for (const type of ["pointerup", "pointercancel"]) {
  $("clim-dial").addEventListener(type, () => {
    if (!dialDrag) return;
    sendDialValue(dialDrag.value);
    dialDrag = null;
  });
}

let libraryRendered = -1; // only rebuild the song list when needed
// Picture in the big square, per input
const SOURCE_ART = { local: "♪", bluetooth: "ᛒ", aux: "AUX", radio: "FM" };
let musicPanelKey = "";

function renderMusic(m) {
  const source = m.source || "local";
  // Input buttons along the top (Music / Bluetooth / AUX / Radio)
  const srcHtml = (m.sources || [["local", "Music"]]).map(([name, label]) =>
    `<button data-source="${name}" class="${name === source ? "on" : ""}">${label}</button>`).join("");
  if ($("music-sources").innerHTML !== srcHtml) $("music-sources").innerHTML = srcHtml;
  $("music-art").textContent = SOURCE_ART[source] || "♪";
  $("music-art").classList.toggle("small-text", source === "aux" || source === "radio");
  // Notes like "USB drive MUSIC: 120 songs" fade away after 8 seconds
  if (m.message !== renderMusic.lastMessage) { renderMusic.lastMessage = m.message; renderMusic.messageAt = Date.now(); }
  $("music-message").textContent = m.message && Date.now() - renderMusic.messageAt < 8000 ? m.message : "";

  // "Now playing" shows whatever the current input is doing
  const now = nowPlaying(m, source);
  $("music-title").textContent = now.title || "-";
  $("music-artist").textContent = now.artist || "";
  $("music-pos").textContent = now.duration ? fmtTime(now.position) : "";
  $("music-dur").textContent = now.duration ? fmtTime(now.duration) : "";
  $("music-progress").style.width = now.duration ? `${Math.min(100, (now.position / now.duration) * 100)}%` : "0";
  // Only swap the play/pause symbol when it actually changes. Rewriting it
  // on every update (several times a second while a song plays) replaced the
  // shape under the finger mid-tap, so the tap was lost and Pause "did nothing".
  const icon = now.playing ? "pause" : "play";
  if ($("icon-play").dataset.icon !== icon) {
    $("icon-play").dataset.icon = icon;
    $("icon-play").innerHTML = now.playing
      ? '<path d="M6 5h4v14H6zm8 0h4v14h-4z"/>'   // pause symbol
      : '<path d="M8 5v14l11-7z"/>';              // play symbol
  }
  $("vol").textContent = m.volume ?? "--";

  // Right side: the song list for local music, or the input's own controls
  $("music-library").classList.toggle("hidden", source !== "local");
  $("music-panel").classList.toggle("hidden", source === "local");
  if (source === "local") renderLibrary(m);
  else renderSourcePanel(source);
}

// Title / artist / progress for the input that's on
function nowPlaying(m, source) {
  if (source === "bluetooth") {
    const b = state.bluetooth || {};
    if (!b.device) return { title: "No phone connected", artist: "Tap Pair a phone, then pick Hamish in your phone's Bluetooth list" };
    return { title: b.title || "Bluetooth audio", artist: b.artist || b.device, playing: b.playing,
             position: b.position, duration: b.duration };
  }
  if (source === "aux") {
    const a = state.aux || {};
    return { title: "AUX input", artist: a.playing ? "Playing from the AUX jack" : "Paused", playing: a.playing };
  }
  if (source === "radio") {
    const r = state.radio || {};
    return { title: `FM ${(r.freq ?? 0).toFixed(1)}`, artist: r.message || (r.playing ? "On air" : "Paused"),
             playing: r.playing };
  }
  return { title: m.title, artist: m.drive ? `${m.artist} · USB ${m.drive}` : m.artist, playing: m.playing,
           position: m.position, duration: m.duration };
}

// The local song list, with a heading for each USB drive and the SD card
function renderLibrary(m) {
  const lib = m.library || [];
  const key = JSON.stringify([lib.length, lib[0] && lib[0].path, m.index]);
  if (key === libraryRendered) return;
  libraryRendered = key;
  let lastDrive = null;
  const anyUsb = lib.some((t) => t.drive);
  $("music-library").innerHTML = lib.map((t, i) => {
    let head = "";
    if (anyUsb && t.drive !== lastDrive) {
      lastDrive = t.drive;
      head = `<li class="drive-head">${t.drive ? `USB: ${escapeHtml(t.drive)}` : "On the Pi"}</li>`;
    }
    return `${head}<li data-index="${i}" class="${i === m.index ? "playing" : ""}">
        <span>${escapeHtml(t.title)}<br><span class="a">${escapeHtml(t.artist)}</span></span>
        <span class="a">${fmtTime(t.duration)}</span></li>`;
  }).join("") || `<li class="muted">No songs yet. Plug in a USB stick with music on it.</li>`;
}

// Bluetooth / AUX / Radio controls (only rebuilt when something changes)
function renderSourcePanel(source) {
  const b = state.bluetooth || {}, a = state.aux || {}, r = state.radio || {};
  const key = JSON.stringify([source, b.device, b.pairing, b.seconds_left, a.playing, r.freq, r.presets, r.playing]);
  if (key === musicPanelKey) return;
  musicPanelKey = key;
  let html = "";
  if (source === "bluetooth") {
    html = b.device
      ? `<h3>Connected: ${escapeHtml(b.device)}</h3><p>Play something on the phone. The buttons here control it.</p>
         <button class="pill" data-cmd="bt.pair">Pair another phone</button>`
      : b.pairing
        ? `<h3>Ready to pair</h3><p>On your phone, open Bluetooth settings and pick <b>Hamish</b>.
           (${b.seconds_left} s left)</p>`
        : `<h3>No phone connected</h3><p>A phone you've paired before connects by itself.</p>
           <button class="pill primary" data-cmd="bt.pair">Pair a phone</button>`;
  } else if (source === "aux") {
    html = `<h3>AUX input</h3><p>Plug a phone or music player into the AUX jack. Its sound plays through the car
            speakers while AUX is selected.</p>`;
  } else if (source === "radio") {
    const saved = (r.presets || []).includes(r.freq);
    // Station name and text from the station itself (RDS), when it sends them
    const esc = (t) => String(t || "").replace(/[&<>"]/g, (ch) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[ch]);
    html = `<div class="radio-freq">${(r.freq ?? 0).toFixed(1)}<small>FM</small></div>
      ${r.station ? `<div class="radio-station">${esc(r.station)}</div>` : ""}
      ${r.radiotext ? `<div class="radio-text">${esc(r.radiotext)}</div>` : ""}
      <div class="radio-row">
        <button class="round" data-radio-step="-1" aria-label="Tune down">◀</button>
        <button class="pill ${saved ? "primary" : ""}" data-cmd="radio.preset">${saved ? "★ Saved" : "☆ Save station"}</button>
        <button class="round" data-radio-step="1" aria-label="Tune up">▶</button></div>
      <div class="presets">${(r.presets || []).map((f) =>
        `<button data-radio-freq="${f}" class="${f === r.freq ? "on" : ""}">${f.toFixed(1)}</button>`).join("")
        || `<p>Save up to 6 stations. ⏮ ⏭ jump between them.</p>`}</div>`;
  }
  $("music-panel").innerHTML = html;
}

// P R N D with the current gear in bold. Uses the car's own gear broadcast
// when we hear it; otherwise only the Pico's reverse wire is known.
function gearHtml(bus) {
  if (bus.seen && bus.gear) {
    const gears = ["P", "R", "N", "D"].concat(bus.gear === "S" ? ["S"] : []);
    return gears.map((g) => (g === bus.gear ? `<b>${g}</b>` : g)).join(" ");
  }
  return state.io && state.io.reverse ? "P <b>R</b> N D" : "";
}

// Full-screen CarPlay (Trae, 23 Dec 2026). The Pi decides (hamish/app.py:
// on while CarPlay shows with a phone connected, off while a warning hasn't
// been seen or after "exit full screen"); the page follows: the status
// panel steps aside, leaving a slim strip with the exit button, speed, the
// app icons and volume (Trae: keep the icons, no gear row or clock). On the car, LIVI's window is resized to the
// same full-screen box (see sendMainRect).
function renderCarplayFull(cp) {
  const showing = currentView() === "carplay";
  const full = !!cp.full && showing;
  const wasFull = document.body.classList.contains("cp-full");
  if (full !== wasFull) {
    // Measure the CarPlay box before and after the switch, then animate
    // between them (animateCarplaySize)
    const before = $("main").getBoundingClientRect();
    document.body.classList.toggle("cp-full", full);
    animateCarplaySize(before, full);
  }
  // The size button: only while CarPlay is on screen with a phone connected
  $("cp-size").classList.toggle("hidden", !(showing && cp.connected));
  $("cp-size").setAttribute("aria-label", full ? "Exit full screen" : "Full screen");
  $("cp-size-label").textContent = full ? "Exit full screen" : "";
  $("cp-size").classList.toggle("is-full", full);
  // Simulator: a pretend CarPlay screen while the pretend phone is connected
  $("cp-fake").classList.toggle("hidden", !(cp.connected && !cp.available));
  if (cp.connected) $("cp-fake-time").textContent = new Date().toLocaleTimeString([], { hour: "numeric", minute: "2-digit" }).replace(/\s?[AP]M$/i, "");
  if ($("sim-carplay")) $("sim-carplay").classList.toggle("on", !!cp.connected);
}

// The full-screen switch, animated (Trae, 23 Dec 2026). The CarPlay box
// glides from its old size and place to the new one ("FLIP": jump to the
// new layout, then start the box drawn where it was and let it ease into
// place), and the car panel slides in from the driver's side when it comes
// back. About a third of a second; skipped with reduced motion.
// (On the car, LIVI's own window snaps to the new size: labwc can't
// animate it. The panel and strip still move smoothly around it.)
const CP_EASE = "cubic-bezier(0.2, 0.8, 0.2, 1)";   // quick start, soft landing
function animateCarplaySize(before, full) {
  if (matchMedia("(prefers-reduced-motion: reduce)").matches) return;
  const main = $("main"), after = main.getBoundingClientRect();
  if (!after.width || !after.height) return;
  // where the old box sits, as a move + stretch of the new one
  const dx = before.left - after.left, dy = before.top - after.top;
  const sx = before.width / after.width, sy = before.height / after.height;
  main.animate([
    { transformOrigin: "0 0", transform: `translate(${dx}px, ${dy}px) scale(${sx}, ${sy})`,
      borderRadius: full ? "2.2vh" : "0" },
    { transformOrigin: "0 0", transform: "none", borderRadius: full ? "0" : getComputedStyle(main).borderRadius },
  ], { duration: 340, easing: CP_EASE });
  if (!full) {
    // coming back: the car panel slides and fades in from its side
    const fromLeft = document.body.classList.contains("panel-left");
    $("status").animate([
      { opacity: 0, transform: `translateX(${fromLeft ? -6 : 6}vw)` },
      { opacity: 1, transform: "none" },
    ], { duration: 380, easing: CP_EASE });
  }
  // the speed in the strip fades in/out with it
  $("cp-mini").animate([{ opacity: 0 }, { opacity: 1 }], { duration: 300, easing: "ease-out" });
}

// Sleek look: the car seen from above in the status panel. Doors open,
// lights and turn signals come from the car's own messages; without them
// (bus not heard) the headlights still follow the Pico's lights wire.
function renderCarPic(bus) {
  const pic = $("car-pic");
  if (!pic) return;
  const seen = !!bus.seen;
  const open = seen ? bus.doors_open || [] : [];
  for (const d of ["fl", "fr", "rl", "rr"]) $(`door-${d}`).classList.toggle("open", open.includes(d));
  const lights = seen ? !!(bus.low_beam || bus.tail_lights) : !!(state.io && state.io.lights);
  pic.classList.toggle("lights", lights);
  // Turn signals and hazards flash with the CSS animation while on
  const hazard = seen && !!bus.hazard;
  $("blink-left").classList.toggle("on", hazard || (seen && bus.blinker === "left"));
  $("blink-right").classList.toggle("on", hazard || (seen && bus.blinker === "right"));
  pic.classList.toggle("braking", seen && !!bus.brake);
}

// "Car status" chips on the Car health page, from the car's own broadcasts.
// Anything worth noticing (door open, no seatbelt) gets the warning colour.
function renderBusStatus(bus) {
  const box = $("bus-status");
  if (!bus.seen) {
    box.innerHTML = `<span class="muted small">Not hearing the car's own messages yet ` +
                    `(the car may be off, or this plug only answers OBD questions).</span>`;
    return;
  }
  const DOORS = { fl: "driver", fr: "passenger", rl: "rear left", rr: "rear right" };
  const doors = bus.doors_open || [];
  const chips = [
    [`Gear ${bus.gear || "-"}${bus.sport ? " (sport)" : ""}${bus.eco ? " (eco)" : ""}`, false],
    [doors.length ? `Open: ${doors.map((d) => DOORS[d] || d).join(", ")}` : "Doors shut", doors.length > 0],
    [bus.seatbelt_unbuckled ? "Seatbelt off" : "Seatbelt on", !!bus.seatbelt_unbuckled],
    [bus.parking_brake ? "Parking brake on" : "Parking brake off", false],
    [bus.high_beam ? "High beams" : bus.low_beam ? "Headlights on" : bus.tail_lights ? "Parking lights" : "Lights off", false],
    [bus.hazard ? "Hazards on" : bus.blinker && bus.blinker !== "none" ? `Blinker ${bus.blinker}` : "", false],
    [bus.locked === undefined ? "" : bus.locked ? "Locked" : "Unlocked", false],
    [bus.brake ? "Brake pressed" : "", false],
    [bus.odometer_mi === undefined ? "" : `${Number(bus.odometer_mi).toLocaleString()} mi`, false],
  ];
  box.innerHTML = chips.filter(([text]) => text)
    .map(([text, warn]) => `<span class="chip ${warn ? "warn" : ""}">${escapeHtml(text)}</span>`).join("");
}

function renderCar(car, codes) {
  renderBusStatus(state.bus || {});
  const st = state.settings || {};
  const unsupported = (state.obd && state.obd.unsupported) || [];
  // One tile per item the driver picked (Settings: car_tiles), in that order
  $("car-grid").innerHTML = (st.car_tiles || []).map((key) => {
    const item = catalogItem(key);
    if (!item) return "";
    const missing = unsupported.includes(key);
    return `<div class="tile ${missing ? "missing" : ""}"><label>${escapeHtml(labelWithFlag(item))}</label>` +
           `<span>${missing ? "n/a" : itemValue(item)}</span><small>${unitText(item.unit)}</small></div>`;
  }).join("");
  renderTilesPicker(st);

  const rows = [];
  for (const c of codes.stored || []) rows.push(row(c, "stored", "Confirmed"));
  for (const c of codes.pending || []) rows.push(row(c, "pending", "Pending"));
  // "No codes stored" only after a full, successful read. After a failed or
  // partial read, an empty list means "don't know", not "all clear".
  const emptyText = codes.status === "ok" ? "No codes stored"
    : codes.status === "partial" ? "No codes found, but the read was incomplete"
    : codes.status === "error" ? "Couldn't read codes"
    : "Codes not read yet";
  $("codes-list").innerHTML = rows.length ? rows.join("") : `<li class="muted">${emptyText}</li>`;
  $("codes-message").textContent = codes.busy ? "Reading..." : codes.message || "";

  function row(c, cls, tag) {
    return `<li><span class="code">${c.code}</span><span style="flex:1">${escapeHtml(c.text)}</span><span class="tag ${cls}">${tag}</span></li>`;
  }
}

// ------------------------------------------------- screen brightness
function renderBrightness() {
  const st = state.settings || {}, d = state.display || {}, io = state.io || {};
  // Simulator: darken the page to show what the backlight would do
  $("sim-dim").style.opacity = (state.ui || {}).simulate ? (1 - (d.brightness ?? 100) / 100) * 0.85 : 0;
  if ($("sim-dimmer")) $("sim-dimmer").textContent = `Dash dimmer ${io.dash_dim ?? 100}%`;
  if ($("bright-pop").classList.contains("hidden")) return;
  for (const [id, key] of [["br-day", "brightness_day"], ["br-night", "brightness_night"]]) {
    if (document.activeElement !== $(id)) $(id).value = st[key] ?? 100;
    $(`${id}-v`).textContent = `${$(id).value}%`;
  }
  const follow = st.brightness_follow_dash !== false;
  const html = [[true, "On"], [false, "Off"]].map(([v, label]) =>
    `<button data-bright-follow="${v}" class="${follow === v ? "on" : ""}">${label}</button>`).join("");
  if ($("br-follow").innerHTML !== html) $("br-follow").innerHTML = html;
  const why = { day: "headlights off, so the Day level",
                night: "headlights on, so the Night level",
                dash: `headlights on, Night level set by the dash dimmer (${io.dash_dim}%)` }[d.reason] || "";
  $("br-now").textContent = `Now ${d.brightness ?? 100}%: ${why}.`;
}

// ------------------------------------------------- backup camera guide lines
// Hamish's size (2019 Highlander), in metres
const WHEELBASE = 2.79, HALF_WIDTH = 0.95, REAR_OVERHANG = 1.0, STEERING_RATIO = 16;
// Distance marks behind the bumper: red / yellow / green, like most cars
const MARKS = [[0.5, "g-red"], [1.0, "g-yellow"], [2.0, "g-green"]], LINE_END = 3.0;
let guideDraft = null;      // while the camera settings are open: unsaved slider values
let guidesKey = "";

// Ground point (x = metres right of centre, z = metres behind the bumper)
// -> screen point in the 0..100 drawing. A simple perspective tuned to look
// like a typical wide-angle backup camera; the settings nudge it to match.
function project(x, z, g) {
  const depth = z + 1.5;                           // keeps near lines from shooting off screen
  return [50 + g.shift + (44 * g.width / 100) * x / depth, 40 + g.up + 90 / depth];
}

// Where each rear corner goes when reversing a distance s with the wheel at
// `steerDeg`. The rear axle drives round a circle of radius wheelbase/tan(wheel angle).
function trackPoint(s, side, curve) {
  let x, y, heading;
  if (Math.abs(curve) < 1e-4) { x = 0; y = s; heading = 0; }
  else { heading = curve * s; x = (1 - Math.cos(heading)) / curve; y = Math.sin(heading) / curve; }
  // side = -1 left corner, +1 right corner, at right angles to the direction of travel
  return [x + side * HALF_WIDTH * Math.cos(heading), y - side * HALF_WIDTH * Math.sin(heading) - REAR_OVERHANG];
}

function drawGuides(g, steerDeg) {
  const svg = $("guides");
  if (!g.show) { svg.innerHTML = ""; return; }
  // Wheel angle = steering wheel angle / steering ratio. Reversing with the
  // wheel turned left swings the back of the car to the left of the picture
  // (backup cameras show a mirror image); "flip" swaps that if it's wrong.
  const wheel = (g.follow ? steerDeg : 0) / STEERING_RATIO * Math.PI / 180;
  const curve = (g.flip ? -1 : 1) * -Math.tan(wheel) / WHEELBASE;
  const toScreen = (p) => project(p[0], p[1], g).map((n) => n.toFixed(2)).join(",");
  let html = "";
  for (const side of [-1, 1]) {
    // Each side line is coloured in pieces: red up to 0.5 m, yellow to 1 m, green after
    let from = 0;   // metres behind the bumper where this piece starts
    for (const [upto, cls] of [[0.5, "g-red"], [1.0, "g-yellow"], [LINE_END, "g-green"]]) {
      const pts = [];
      for (let z = from; z <= upto + 1e-6; z += 0.1) pts.push(toScreen(trackPoint(z + REAR_OVERHANG, side, curve)));
      html += `<polyline points="${pts.join(" ")}" class="${cls}"/>`;
      from = upto;
    }
  }
  // Cross lines at each distance mark
  for (const [d, cls] of MARKS) {
    html += `<polyline points="${toScreen(trackPoint(d + REAR_OVERHANG, -1, curve))} ${toScreen(trackPoint(d + REAR_OVERHANG, 1, curve))}" class="${cls}"/>`;
  }
  svg.innerHTML = html;
}

function renderCamera() {
  const st = state.settings || {};
  const g = guideDraft || st.camera_guides || { show: true, follow: true, flip: false, up: 0, width: 100, shift: 0 };
  const steer = state.steering || {};
  const key = JSON.stringify([g, steer.angle_deg, steer.seen]);
  if (key !== guidesKey) { guidesKey = key; drawGuides(g, steer.seen ? steer.angle_deg : 0); }
  if ($("cam-settings").classList.contains("hidden")) return;
  // Settings panel
  const onOff = (id, k) => {
    const html = [[true, "On"], [false, "Off"]].map(([v, label]) =>
      `<button data-guide="${k}" data-value="${v}" class="${g[k] === v ? "on" : ""}">${label}</button>`).join("");
    if ($(id).innerHTML !== html) $(id).innerHTML = html;
  };
  onOff("cg-show", "show"); onOff("cg-follow", "follow"); onOff("cg-flip", "flip");
  for (const k of ["up", "width", "shift"]) if (document.activeElement !== $(`cg-${k}`)) $(`cg-${k}`).value = g[k];
  $("cg-steer").textContent = steer.seen
    ? `Steering wheel: ${Math.abs(Math.round(steer.angle_deg))}° ${steer.angle_deg > 0 ? "left" : steer.angle_deg < 0 ? "right" : ""}`
    : "No steering signal from the car yet, so the lines stay straight.";
  $("cg-lock").textContent = st.locked ? "Settings are locked while moving. Stop to adjust." : "";
  $("cam-settings").querySelectorAll("button, input").forEach((el) => {
    if (el.id !== "cg-done") el.disabled = !!st.locked;
  });
}

function saveGuides() {
  if (guideDraft) send({ cmd: "settings.set", key: "camera_guides", value: guideDraft });
}

// ------------------------------------------------- data catalog and checklists
// The catalog (every number the screen can show) comes from the Pi in
// state.settings.catalog; see hamish/display_items.py.
function catalogItem(key) {
  return ((state.settings || {}).catalog || []).find((i) => i.key === key);
}
const unitText = (unit) => (unit === "F" ? "°F" : unit);

// Look up an item's current number and format it, or "--" if there's none
function itemValue(item) {
  const car = state.car || {};
  let v;
  if (item.source === "car") v = car.online ? car[item.key] : null;
  else if (item.source === "fuel") v = car.online ? (state.fuel || {})[item.key] : null;
  else if (item.source === "bus") v = (state.bus || {}).seen ? state.bus[item.key] : null;
  else if (item.source === "tpms") v = (state.tpms || {})[item.key];
  else v = (state.climate || {})[item.key];
  if (v === undefined || v === null) return "--";
  return Number(v).toLocaleString(undefined, { minimumFractionDigits: item.decimals, maximumFractionDigits: item.decimals });
}

// Readings whose decoding hasn't been confirmed on Hamish yet (e.g. Toyota
// transmission temp, taken from Tacoma data) say so next to their name, so a
// number from them is never mistaken for a checked one.
function labelWithFlag(item) {
  const unverified = (state.obd && state.obd.unverified) || [];
  return unverified.includes(item.key) ? `${item.label} (unverified)` : item.label;
}

// Status panel: clock / big speed / rpm bar can be hidden, then one row per picked item
function renderPanel(st) {
  let picked = st.panel_items || [];
  for (const el of document.querySelectorAll("#status [data-part]")) {
    el.classList.toggle("gone", !picked.includes(el.dataset.part));
  }
  // Towing mode: a reminder chip, and the transmission temperature joins the
  // readings (just after coolant) if it isn't picked already
  $("tow-chip").classList.toggle("hidden", !st.towing);
  // With the trailer plug inputs fitted, the chip opens the trailer light
  // check, and its arrows flash with the trailer's turn signals at the plug
  const trl = state.trailer || {};
  $("tow-chip").dataset.view = trl.fitted ? "trailer" : "fuel";
  $("tow-chip").setAttribute("aria-label", trl.fitted
    ? "Towing mode is on. Open the trailer light check" : "Towing mode is on. Open the Fuel page");
  for (const side of ["left", "right"]) {
    const at = (trl.plug || {})[side];
    $(`tow-${side}`).classList.toggle("hidden", !trl.fitted);
    $(`tow-${side}`).classList.toggle("flash", at === "flashing");
    $(`tow-${side}`).classList.toggle("lit", at === "on");
  }
  if (st.towing && !picked.includes("trans_f")) {
    const at = picked.indexOf("coolant_f");
    picked = at >= 0 ? [...picked.slice(0, at + 1), "trans_f", ...picked.slice(at + 1)] : [...picked, "trans_f"];
  }
  $("stats").innerHTML = picked.map(catalogItem).filter(Boolean).map((item) => {
    const v = itemValue(item);
    return `<div><label>${escapeHtml(labelWithFlag(item))}</label><span>${v === "--" ? v : `${v}${item.unit === "F" ? "°F" : " " + item.unit}`}</span></div>`;
  }).join("");
}

// One checklist button. "note" = small grey text under the name.
function checkButton(attr, key, label, on, note, missing) {
  return `<button ${attr}="${key}" class="${on ? "on" : ""} ${missing ? "missing" : ""}">
    <span class="box">${on ? "✓" : ""}</span><span>${escapeHtml(label)}${note ? `<small>${escapeHtml(note)}</small>` : ""}</span></button>`;
}

// Tap an item: add it to the end of the list, or take it out
function toggleInList(list, key) {
  return list.includes(key) ? list.filter((k) => k !== key) : [...list, key];
}

let tilesKey = "";
function renderTilesPicker(st) {
  const open = !$("tiles-picker").classList.contains("hidden");
  const obd = state.obd || {};
  const key = JSON.stringify([open, st.car_tiles, obd.supported, obd.unsupported, st.locked]);
  if (key === tilesKey) return;   // only rebuild when something changed
  tilesKey = key;
  const picked = st.car_tiles || [];
  $("tiles-note").textContent = st.locked
    ? "Settings are locked while driving."
    : `Pick up to ${st.max_tiles || 12} (${picked.length} picked). Greyed out = this car doesn't report it.`;
  $("tiles-list").innerHTML = (st.catalog || []).map((item) => {
    const missing = (obd.unsupported || []).includes(item.key);
    const note = missing ? "not on this car" : item.note || (item.source === "climate" ? "needs the cabin sensor" : "");
    return checkButton("data-tile", item.key, item.label, picked.includes(item.key), note, missing);
  }).join("");
  $("tiles-list").querySelectorAll("button").forEach((b) => (b.disabled = !!st.locked));
}

// Settings > Layout: what the status panel shows
function renderPanelPicker(st) {
  const picked = st.panel_items || [];
  const unsupported = (state.obd && state.obd.unsupported) || [];
  const extras = [["clock", "Clock"], ["speed", "Big speed"], ["rpm_bar", "Engine rpm bar"]];
  const numbers = picked.filter((k) => catalogItem(k)).length;
  $("panel-note").textContent = `Up to ${st.max_panel || 8} readings (${numbers} picked).`;
  $("panel-list").innerHTML =
    extras.map(([k, label]) => checkButton("data-panel-item", k, label, picked.includes(k), "", false)).join("") +
    (st.catalog || []).map((item) => {
      const missing = unsupported.includes(item.key);
      return checkButton("data-panel-item", item.key, item.label, picked.includes(item.key),
                         missing ? "not on this car" : item.note || "", missing);
    }).join("");
}

function renderFuel(f, online) {
  const show = (v, unit = "") => (online && v !== null && v !== undefined ? `${v}${unit}` : "--");
  $("fuel-range").textContent = show(f.range_miles);
  $("range-card").classList.toggle("low", online && f.range_miles != null && f.range_miles <= 30);
  $("fuel-gauge-fill").style.width = `${online ? f.level_pct || 0 : 0}%`;
  $("fuel-left").textContent = online && f.level_pct != null
    ? `${Math.round(f.level_pct)}% · ${f.gallons_left} gal in the tank` : "--";
  // The range secretly keeps a 20 mi reserve; that is deliberately NOT shown.
  // In Towing mode the range (and this line) use the towing average.
  $("fuel-reserve").textContent = f.towing
    ? `Towing: based on your towing average of ${f.average_mpg ?? "--"} mpg.`
    : `Based on your average of ${f.average_mpg ?? "--"} mpg.`;
  $("fuel-avg-label").textContent = f.towing ? "Towing average" : "Average, last ~100 mi";
  // The switch follows the setting straight away (the numbers follow within a second)
  const towing = !!(state.settings || {}).towing;
  $("fuel-trailer").classList.toggle("hidden", !(state.trailer || {}).fitted);   // only with the hitch inputs
  $("fuel-towing").textContent = towing ? "Towing: on" : "Towing: off";
  $("fuel-towing").classList.toggle("on", towing);
  $("fuel-towing").setAttribute("aria-pressed", String(towing));
  $("fuel-instant").textContent = show(f.instant_mpg);
  $("fuel-drive").textContent = f.drive_mpg != null ? `${f.drive_mpg} mpg · ${f.drive_miles} mi` : `-- mpg · ${f.drive_miles ?? 0} mi`;
  $("fuel-trip").textContent = f.trip_mpg != null ? `${f.trip_mpg} mpg · ${f.trip_miles} mi` : `-- mpg · ${f.trip_miles ?? 0} mi`;
  $("fuel-avg").textContent = show(f.average_mpg, " mpg");

  // Bar chart: each bar = average MPG over 10 minutes, the last one still filling
  const chart = f.chart || [];
  const key = JSON.stringify([chart, f.chart_now]);
  if ($("fuel-chart").dataset.key !== key) {
    $("fuel-chart").dataset.key = key;
    const all = [...chart, f.chart_now ?? null];
    const top = Math.max(30, ...all.filter((v) => v !== null));
    const bar = (v, now) => v === null
      ? `<div class="gap"></div>`                                  // parked the whole 10 minutes
      : `<div class="${now ? "now" : ""}" style="height:${(v / top) * 100}%"><span>${Math.round(v)}</span></div>`;
    const bars = [...chart.map((v) => bar(v, false)), bar(f.chart_now ?? null, true)];
    while (bars.length < 13) bars.unshift(`<div class="gap"></div>`);   // fill from the right
    $("fuel-chart").innerHTML = bars.join("");
  }
}

// ------------------------------------------------------ trailer light check
// hamish/trailer decides; this draws it. The picture's lamps and the chips
// show what reaches the trailer PLUG: grey = no power, red = on (brake or
// running lights), amber blinking = flashing (a turn signal or the hazards).
const TRL_STEPS = [
  // [check, what to do, what it says once seen at the plug]
  ["tail", "Turn on the headlights", "Running lights reach the plug"],
  ["left", "Signal left", "Left signal reaches the plug"],
  ["right", "Signal right", "Right signal reaches the plug"],
  ["brake", "Press the brake", "Brake lights reach the plug"],
];
// Which faults (hamish/trailer ids) cross out which step
const TRL_STEP_FAULTS = { tail: ["tail"], left: ["left-turn"], right: ["right-turn"], brake: ["left-brake", "right-brake"] };

function renderTrailer(t) {
  const view = $("view-trailer");
  const plug = t.plug || {};
  const faults = t.faults || [];
  const faultIds = new Set(faults.map((f) => f.id));
  view.classList.toggle("off", !t.fitted);
  view.classList.toggle("offline", !!t.fitted && !t.link);

  // The picture: running lights glow red; each back corner lamp is red when
  // steadily on (brake) and blinks amber when flashing
  const look = (s) => (s === "flashing" ? "flash" : s === "on" ? "lit" : "");
  for (const lamp of view.querySelectorAll(".trl-lamp.run")) lamp.classList.toggle("lit", plug.tail === "on");
  for (const side of ["left", "right"]) {
    $(`trl-lamp-${side}`).setAttribute("class", `trl-lamp side ${look(plug[side])}`);
  }
  $("trl-plug").classList.toggle("live", !!t.link);

  // Chips under the picture; a red outline where something isn't reaching the plug
  const bad = (prefix) => [...faultIds].some((id) => id.startsWith(prefix));
  $("trl-chip-tail").className = `trl-chip ${plug.tail === "on" ? "lit" : ""} ${bad("tail") ? "fault" : ""}`;
  $("trl-chip-left").className = `trl-chip ${look(plug.left)} ${bad("left") ? "fault" : ""}`;
  $("trl-chip-right").className = `trl-chip ${look(plug.right)} ${bad("right") ? "fault" : ""}`;
  $("trl-chip-brake").className = `trl-chip ${t.brake ? "lit" : ""} ${faultIds.has("left-brake") || faultIds.has("right-brake") ? "fault" : ""}`;

  // The light check: a tick once each light has been seen at the plug, a
  // cross while it has a fault
  const checks = t.checks || {};
  $("trl-steps").innerHTML = TRL_STEPS.map(([key, todo, done]) => {
    const wrong = TRL_STEP_FAULTS[key].some((id) => faultIds.has(id));
    const ok = !!checks[key] && !wrong;
    return `<li class="${ok ? "ok" : wrong ? "bad" : ""}"><span class="box">${ok ? "✓" : wrong ? "✗" : ""}</span>
      <span>${escapeHtml(ok ? done : todo)}</span></li>`;
  }).join("");
  $("trl-faults").innerHTML = faults.map((f) =>
    `<div class="trl-fault"><b>${escapeHtml(f.title)}</b><span>${escapeHtml(f.detail)}</span></div>`).join("");

  // Small print: what it can't see, and anything it's missing right now
  const notes = [];
  if (!t.fitted) {
    notes.push("The trailer plug inputs aren't fitted. Once they're wired at the hitch, set [trailer] enabled = true in the settings file.");
  } else {
    notes.push("This checks for power at Hamish's trailer plug. It can't see the trailer's own bulbs, so look at those too.");
    if (!t.link) notes.push("No reading from the trailer plug right now: the Pico isn't reporting.");
    else if (!t.car_data) notes.push("Hamish's turn signal and brake data isn't coming through, so only the running lights can be warned about.");
  }
  $("trl-note").textContent = notes.join("\n");
}

function renderPower(p) {
  // Key off: the drive report covers the screen while counting down / kept on
  const showReport = p.state === "shutting_down" || p.state === "holding";
  $("report").classList.toggle("hidden", !showReport);
  if (showReport) renderReport(state.report || {}, p);

  if (p.state === "off") {
    showOverlay("Goodbye", "Shutting down now.", []);
    $("overlay").dataset.kind = "power";
  } else if ($("overlay").dataset.kind === "power") {
    hideOverlay();
  }
}

let reportKey = "";   // only rebuild the lists when the report changes
function renderReport(r, p) {
  // Countdowns: 30 s on the "Keep showing" button; once kept, the time left
  // before it turns off by itself (15 min max) at the top
  const left = p.seconds_left ?? 0;
  const mmss = `${Math.floor(left / 60)}:${String(left % 60).padStart(2, "0")}`;
  $("report-timer").textContent = p.state === "holding"
    ? `Kept on. Turns off by itself in ${mmss}`
    : `Screen turns off in ${left} s`;
  $("report-keep").classList.toggle("hidden", p.state === "holding");
  $("report-keep-count").textContent = left;
  $("report-keep-bar").style.width = `${Math.min(100, (left / (p.countdown_from || 30)) * 100)}%`;

  const key = JSON.stringify(r);
  if (key === reportKey) return;
  reportKey = key;
  $("report-title").textContent = r.all_ok ? "Drive report: all good" : "Drive report";

  const val = (v) => (v === null || v === undefined ? "--" : v);
  const minutes = r.moving_minutes >= 60
    ? [`${Math.floor(r.moving_minutes / 60)}:${String(r.moving_minutes % 60).padStart(2, "0")}`, "h"]
    : [r.moving_minutes === 0 && r.distance_miles > 0 ? "<1" : val(r.moving_minutes), "min"];
  const stats = [
    ["Distance", val(r.distance_miles), "mi"], ["Driving time", ...minutes],
    ["Average", val(r.average_mpg), "mpg"], ["Fuel used", val(r.fuel_used_gallons), "gal"],
    ["Range left", val(r.range_miles), "mi"],
  ];
  $("report-stats").innerHTML = stats.map(([l, v, u]) =>
    `<div><label>${l}</label><span>${v}</span><small>${u}</small></div>`).join("");

  // ✓ = stayed in the healthy range all drive, ! = worth a look, – = no reading
  // Each line fades in one after another (--i = its place in the list)
  $("report-checks").innerHTML = (r.checks || []).map((c, i) => {
    const cls = c.missing ? "missing" : c.ok ? "" : "warn";
    const mark = c.missing ? "–" : c.ok ? "✓" : "!";
    return `<li class="${cls}" style="--i:${i}"><span class="mark">${mark}</span><span class="what">${escapeHtml(c.name)}</span>
              <span class="seen">${escapeHtml(c.detail)}</span></li>`;
  }).join("");

  const codes = r.codes || [];
  $("report-codes").innerHTML = codes.length
    // the fault codes follow on after the health check lines
    ? codes.map((c, i) => `<li style="--i:${(r.checks || []).length + i}"><span class="code">${escapeHtml(c.code)}</span>
         <span style="flex:1">${escapeHtml(c.text)}</span>
         ${c.new ? '<span class="tag new">New this drive</span>' : ""}
         <span class="tag ${c.kind}">${c.kind === "stored" ? "Confirmed" : "Pending"}</span></li>`).join("")
    : `<li style="--i:${(r.checks || []).length}"><span class="mark">✓</span>No fault codes</li>`;
}

// ------------------------------------------------------------- settings
const THEMES = [
  ["midnight", "Midnight", ["#0b0c0e", "#16181c", "#3e8bff"]],
  ["graphite", "Graphite", ["#141517", "#202226", "#8ab4f8"]],
  ["daylight", "Daylight", ["#e9ecf0", "#ffffff", "#1a73e8"]],
  ["highlander-red", "Highlander red", ["#0b0c0e", "#16181c", "#e5383b"]],
  ["ocean", "Ocean", ["#06121a", "#0d1e29", "#2ec4b6"]],
  // Two themes in TrailCurrent's colours (their Fireside screen and Overlook app)
  ["sage", "Sage", ["#ebebeb", "#e6efdf", "#3d7b31"]],
  ["trail", "Trail", ["#000000", "#1a1a1a", "#7bc96a"]],
];
const CHOICES = {
  volume_mode: [["fixed", "Startup volume"], ["last", "Last used"]],
  startup_seconds: [[2, "2 s"], [3, "3 s"], [5, "5 s"], [8, "8 s"]],
  status_panel: [["hide", "Hide"], ["left", "Left"], ["right", "Right"]],
  panel_width: [["narrow", "Narrow"], ["normal", "Normal"], ["wide", "Wide"]],
  bar_size: [["compact", "Compact"], ["normal", "Normal"], ["large", "Large"]],
  text_size: [["auto", "Auto"], ["normal", "Normal"], ["large", "Large"]],
  look: [["sleek", "Sleek"], ["classic", "Classic"]],
};
// Startup screen styles, in the drop-down
const STARTUP_STYLES = [["animated", "Light beam + name"], ["simple", "Name fades in"], ["glow", "Glowing name"],
                        ["image", "Your own picture"], ["off", "Off"]];
const APP_NAMES = { carplay: "CarPlay", phone: "Phone", music: "Music", camera: "Camera", car: "Car health", fuel: "Fuel", system: "Settings" };
let settingsKey = "";  // only rebuild the settings controls when something changed
// Which theme the Theme tab is choosing: "day" (normal) or "night" (headlights on)
let themeSlot = "day";

// The theme to show right now: the night theme while the headlights are on
// (the Pico reports the radio plug's ILL+ wire as io.lights), else the day one.
function currentThemeId(s) {
  const night = state.io && state.io.lights && s.night_theme && s.night_theme !== "same";
  return night ? s.night_theme : s.theme;
}

function renderSettings(s) {
  if (!s.theme) return;
  // Apply theme and layout to the whole screen (these work while driving too).
  // While the custom theme editor is open, it controls the colours instead.
  if (editor && s.locked) closeEditor();   // started driving mid-edit: drop the unsaved colours
  if (!editor) applyTheme(currentThemeId(s), s.custom_themes);
  // Overall look: Sleek (Tesla-style, the default) or Classic (style.css explains)
  document.body.classList.toggle("look-sleek", s.look !== "classic");
  document.body.classList.toggle("panel-hidden", s.status_panel === "hide");
  document.body.classList.toggle("panel-left", s.status_panel === "left");
  document.body.classList.toggle("panel-narrow", s.panel_width === "narrow");
  document.body.classList.toggle("panel-wide", s.panel_width === "wide");
  document.body.classList.toggle("bar-compact", s.bar_size === "compact");
  document.body.classList.toggle("bar-large", s.bar_size === "large");
  // Text size: "auto" makes the small print bigger on small screens (7 inch, 480 px tall)
  const big = s.text_size === "large" || (s.text_size !== "normal" && window.innerHeight < 600);
  document.documentElement.style.setProperty("--ts", big ? 1.3 : 1);
  (s.app_order || []).forEach((app, i) => {
    const b = document.querySelector(`.apps [data-view="${app}"]`);
    if (b) b.style.order = i;
  });

  // Driving lock: grey out every control on the settings screen
  $("set-lock").classList.toggle("hidden", !s.locked);
  $("set-fields").disabled = !!s.locked;
  $("set-message").textContent = s.message || "";

  const key = JSON.stringify([s.eq_preset, s.eq_gains, s.theme, s.night_theme, themeSlot, !!(state.io && state.io.lights), s.panel_width, s.bar_size, s.text_size,
                              s.app_order, s.startup_style, s.startup_seconds, s.startup_text, s.startup_subtext,
                              state.startup, s.status_panel, s.custom_themes,
                              s.volume_mode, s.startup_volume, s.panel_items, state.obd && state.obd.unsupported]);
  if (key === settingsKey || document.activeElement?.type === "range") return;  // don't fight a moving slider
  settingsKey = key;

  $("eq-presets").innerHTML = [...(s.presets || []), "Custom"].map((p) =>
    `<button data-preset="${p}" class="${p === s.eq_preset ? "on" : ""}" ${p === "Custom" ? "disabled" : ""}>${p}</button>`).join("");
  $("eq-bands").innerHTML = (s.bands || []).map((label, i) => {
    const g = s.eq_gains[i];
    return `<div><b>${g > 0 ? "+" : ""}${g}</b><input type="range" min="-12" max="12" step="1" value="${g}"
              data-band="${i}" aria-label="${label} Hz"><span>${label}</span></div>`;
  }).join("");

  // Day / Night picker: which slot the swatches below choose for
  $("theme-slot").innerHTML = [["day", "Day"], ["night", "Night (headlights on)"]].map(([v, label]) =>
    `<button data-theme-slot="${v}" class="${themeSlot === v ? "on" : ""}">${label}</button>`).join("");
  const lightsOn = !!(state.io && state.io.lights);
  $("theme-slot-note").textContent = s.night_theme === "same"
    ? "Night uses the day theme. Pick a night theme to switch when the headlights come on."
    : `Headlights are ${lightsOn ? "on, so the night theme is showing" : "off, so the day theme is showing"}.`;

  // Built-in themes, then the driver's saved custom themes, then "+ Custom".
  // In the Night slot there is also "Same as day" at the front.
  // Tapping a custom theme that is already on opens it in the editor.
  const active = themeSlot === "night" ? s.night_theme : s.theme;
  const customs = (s.custom_themes || []).map((t) => [t.id, t.name, [t.colors.bg, t.colors.panel, t.colors.accent]]);
  const same = themeSlot === "night" ? [["same", "Same as day", []]] : [];
  $("theme-list").innerHTML = [...same, ...THEMES, ...customs].map(([id, name, colors]) =>
    `<button data-theme-id="${id}" class="${id === active ? "on" : ""}">
       <i>${colors.length ? colors.map((c) => `<b style="background:${c}"></b>`).join("") : "="}</i>${escapeHtml(name)}${
         id === active && id.startsWith("custom-") ? " <small class='muted'>(tap to edit)</small>" : ""}</button>`).join("")
    + `<button class="add" id="theme-new"><i>+</i>Custom</button>`;

  for (const box of document.querySelectorAll(".choice[data-key]")) {
    const k = box.dataset.key;
    box.innerHTML = CHOICES[k].map(([v, label]) =>
      `<button data-set="${k}" data-value="${v}" class="${s[k] === v ? "on" : ""}">${label}</button>`).join("");
  }
  // Startup screen
  $("startup-style").innerHTML = STARTUP_STYLES.map(([v, label]) =>
    `<option value="${v}" ${v === s.startup_style ? "selected" : ""}>${label}</option>`).join("");
  $("startup-text").textContent = s.startup_text || "(no words)";
  $("startup-subtext").textContent = s.startup_subtext || "(no second line)";
  $("startup-words-row").classList.toggle("dim", s.startup_style === "image" || s.startup_style === "off");
  const pic = state.startup || {};
  $("startup-thumb").classList.toggle("hidden", !pic.has_image);
  if (pic.has_image) $("startup-thumb").src = startupImageUrl();
  $("startup-image-note").textContent = pic.message ||
    (pic.has_image ? "" : "Put startup.png on a USB stick, plug it in, then tap Load");

  // Startup volume: only matters when "Startup volume" is picked; "Last used"
  // starts where you left off (never above 75, so it can't blast you)
  $("startup-volume").value = s.startup_volume ?? 40;
  $("startup-volume-value").textContent = s.startup_volume ?? 40;
  $("startup-volume-row").classList.toggle("dim", s.volume_mode === "last");

  renderPanelPicker(s);

  const order = s.app_order || [];
  // Left to right, the same way the buttons sit in the bottom bar
  $("app-order").innerHTML = order.map((app, i) => `<li>
      <button data-move="${i}" data-dir="-1" ${i === 0 ? "disabled" : ""} aria-label="Move left">◀</button>
      <span class="order-app">${appIcon(app)}${APP_NAMES[app]}</span>
      <button data-move="${i}" data-dir="1" ${i === order.length - 1 ? "disabled" : ""} aria-label="Move right">▶</button></li>`).join("");
}

// The same icon as the app's button in the bottom bar, so the order list
// looks like the bar it changes
function appIcon(app) {
  const svg = document.querySelector(`.apps [data-view="${app}"] svg`);
  return svg ? svg.outerHTML : "";
}

// ------------------------------------------------------------- custom themes
// Colours for each built-in theme's four editable parts, so "+ Custom" can
// start from whatever theme is on now (keep in step with style.css).
const THEME_BASE = {
  midnight: { bg: "#0b0c0e", panel: "#16181c", accent: "#3e8bff", text: "#f2f3f5" },
  graphite: { bg: "#141517", panel: "#202226", accent: "#8ab4f8", text: "#f2f3f5" },
  daylight: { bg: "#e9ecf0", panel: "#ffffff", accent: "#1a73e8", text: "#14161a" },
  "highlander-red": { bg: "#0b0c0e", panel: "#16181c", accent: "#e5383b", text: "#f2f3f5" },
  ocean: { bg: "#06121a", panel: "#0d1e29", accent: "#2ec4b6", text: "#f2f3f5" },
  sage: { bg: "#ebebeb", panel: "#e6efdf", accent: "#3d7b31", text: "#1a1a1a" },
  trail: { bg: "#000000", panel: "#1a1a1a", accent: "#7bc96a", text: "#ffffff" },
};
const SLOT_NAMES = { bg: "Background", panel: "Panels", accent: "Highlight", text: "Writing" };
// The colour variables a custom theme sets. The four picked colours make the rest.
const CUSTOM_VARS = ["--bg", "--panel", "--accent", "--text", "--panel-2", "--line", "--muted", "--on-bg"];
let editor = null;   // while editing: { id (or null for new), colors, slot }

function applyTheme(themeId, customThemes) {
  const custom = (customThemes || []).find((t) => t.id === themeId);
  applyColors(custom ? custom.colors : null, custom ? "custom" : themeId);
}

function applyColors(colors, skin) {
  const st = document.body.style;
  document.body.dataset.skin = skin;
  if (!colors) { CUSTOM_VARS.forEach((v) => st.removeProperty(v)); return; }  // built-in: style.css does it
  st.setProperty("--bg", colors.bg);
  st.setProperty("--panel", colors.panel);
  st.setProperty("--accent", colors.accent);
  st.setProperty("--text", colors.text);
  // In-between shades are mixed from the picked colours so everything matches
  st.setProperty("--panel-2", `color-mix(in srgb, ${colors.panel} 85%, ${colors.text})`);
  st.setProperty("--line", `color-mix(in srgb, ${colors.panel} 88%, ${colors.text})`);
  st.setProperty("--muted", `color-mix(in srgb, ${colors.text} 55%, ${colors.bg})`);
  st.setProperty("--on-bg", `color-mix(in srgb, ${colors.accent} 25%, ${colors.panel})`);
}

// "#rrggbb" <-> hue (0-359), saturation and lightness (0-100), for the sliders
function hexToHsl(hex) {
  const n = parseInt(hex.slice(1), 16), r = (n >> 16) / 255, g = ((n >> 8) & 255) / 255, b = (n & 255) / 255;
  const max = Math.max(r, g, b), min = Math.min(r, g, b), l = (max + min) / 2, d = max - min;
  let h = 0, sat = 0;
  if (d) {
    sat = d / (1 - Math.abs(2 * l - 1));
    h = max === r ? ((g - b) / d) % 6 : max === g ? (b - r) / d + 2 : (r - g) / d + 4;
    h = (h * 60 + 360) % 360;
  }
  return [Math.round(h), Math.round(sat * 100), Math.round(l * 100)];
}
function hslToHex(h, sat, l) {
  sat /= 100; l /= 100;
  const k = (n) => (n + h / 30) % 12, a = sat * Math.min(l, 1 - l);
  const f = (n) => Math.round(255 * (l - a * Math.max(-1, Math.min(k(n) - 3, 9 - k(n), 1))));
  return "#" + [f(0), f(8), f(4)].map((x) => x.toString(16).padStart(2, "0")).join("");
}

function openEditor(id) {
  const s = state.settings || {};
  const custom = (s.custom_themes || []).find((t) => t.id === id);
  // Start from the custom theme being edited, or from the theme that's on now
  const slotTheme = themeSlot === "night" && s.night_theme !== "same" ? s.night_theme : s.theme;
  const slotCustom = (s.custom_themes || []).find((t) => t.id === slotTheme);
  const start = custom ? custom.colors : slotCustom ? slotCustom.colors : THEME_BASE[slotTheme] || THEME_BASE.midnight;
  editor = { id: custom ? id : null, colors: { ...start }, slot: "accent" };
  $("theme-list").classList.add("hidden");
  $("theme-editor").classList.remove("hidden");
  document.body.classList.add("no-fade");    // sliders change colours instantly
  drawEditor();
}

function closeEditor() {
  editor = null;
  document.body.classList.remove("no-fade");
  $("theme-editor").classList.add("hidden");
  $("theme-list").classList.remove("hidden");
  renderSettings(state.settings || {});   // put the saved theme back on screen
}

function drawEditor() {
  $("te-slots").innerHTML = Object.entries(SLOT_NAMES).map(([slot, name]) =>
    `<button data-slot="${slot}" class="${slot === editor.slot ? "on" : ""}">
       <b style="background:${editor.colors[slot]}"></b>${name}</button>`).join("");
  const [h, sat, l] = hexToHsl(editor.colors[editor.slot]);
  $("te-h").value = h; $("te-s").value = sat; $("te-l").value = l;
  // "Save" and "Delete" only make sense for a custom theme that already exists
  $("te-save").classList.toggle("hidden", !editor.id);
  $("te-delete").classList.toggle("hidden", !editor.id);
  applyColors(editor.colors, "custom");   // live preview on the whole screen
}

// Colour sliders: preview live while the finger moves (nothing is saved yet)
document.addEventListener("input", (event) => {
  if (!editor || !["te-h", "te-s", "te-l"].includes(event.target.id)) return;
  editor.colors[editor.slot] = hslToHex(+$("te-h").value, +$("te-s").value, +$("te-l").value);
  drawEditor();
});

// Startup volume slider: show the number while dragging, save when the finger lifts
document.addEventListener("input", (event) => {
  if (event.target.id === "startup-volume") $("startup-volume-value").textContent = event.target.value;
});
document.addEventListener("change", (event) => {
  if (event.target.id !== "startup-volume") return;
  send({ cmd: "settings.set", key: "startup_volume", value: Number(event.target.value) });
  event.target.blur();
});

// Brightness sliders: show the number while dragging, save when the finger lifts
document.addEventListener("input", (event) => {
  if (event.target.id === "br-day" || event.target.id === "br-night") {
    $(`${event.target.id}-v`).textContent = `${event.target.value}%`;
  }
});
document.addEventListener("change", (event) => {
  const key = { "br-day": "brightness_day", "br-night": "brightness_night" }[event.target.id];
  if (!key) return;
  send({ cmd: "settings.set", key, value: Number(event.target.value) });
  event.target.blur();
});

// Camera guide sliders: move the lines live, save when the finger lifts
document.addEventListener("input", (event) => {
  const m = /^cg-(up|width|shift)$/.exec(event.target.id);
  if (!m || !guideDraft) return;
  guideDraft = { ...guideDraft, [m[1]]: Number(event.target.value) };
  renderCamera();
});
document.addEventListener("change", (event) => {
  if (/^cg-(up|width|shift)$/.test(event.target.id)) { saveGuides(); event.target.blur(); }
});

// Startup screen drop-down
document.addEventListener("change", (event) => {
  if (event.target.id !== "startup-style") return;
  send({ cmd: "settings.set", key: "startup_style", value: event.target.value });
});

// Equalizer sliders: send the new value when the finger lifts
document.addEventListener("change", (event) => {
  const band = event.target.dataset.band;
  if (band === undefined) return;
  const gains = [...(state.settings.eq_gains || [])];
  gains[Number(band)] = Number(event.target.value);
  send({ cmd: "settings.set", key: "eq_gains", value: gains });
  event.target.blur();
});

// Tell the Pi where the main area is, so the CarPlay window can line up with
// it, and where full screen is (fx..fh): the whole window apart from the
// slim strip at the bottom (--strip-h in style.css, 9vh) and the simulator bar.
// Skipped while in full screen, when #main is the full-screen box: the normal
// box is still the one from before.
let lastRect = "";
function sendMainRect() {
  if (document.body.classList.contains("cp-full")) return;
  const r = $("main").getBoundingClientRect();
  const simH = document.body.classList.contains("sim") && !$("simbar").classList.contains("hidden")
    ? $("simbar").offsetHeight : 0;
  const stripH = Math.round(innerHeight * 0.09);
  const rect = { x: Math.round(r.left), y: Math.round(r.top), w: Math.round(r.width), h: Math.round(r.height),
                 fx: 0, fy: simH, fw: innerWidth, fh: innerHeight - simH - stripH };
  const k = JSON.stringify(rect);
  if (k !== lastRect) { lastRect = k; send({ cmd: "ui.main_rect", ...rect }); }
}
new ResizeObserver(sendMainRect).observe($("main"));

// ------------------------------------------------------------- NAS (Settings > Data)
const NAS_FIELDS = [
  ["server", "Server", "e.g. 192.168.1.20 or nas.local"], ["share", "Share", "the shared folder, e.g. car"],
  ["folder", "Folder", "optional, e.g. Hamish/drives"], ["username", "User name", "a NAS account"],
  ["password", "Password", ""],
];
let nasDraft = null;   // what's being typed in, before Save (null = show what's saved)
let nasKey = "";       // only redraw the fields when something changed (keeps taps reliable)

function renderNas(n) {
  if (n.server === undefined) return;
  const d = nasDraft || {};
  $("nas-message").textContent = n.busy ? "Working..." : n.message || "";
  $("nas-waiting").textContent = n.waiting ?? "-";
  $("nas-last").textContent = n.last_upload ? n.last_upload.replace("T", " ") : "not yet";
  $("nas-test").disabled = !!n.busy;
  const key = JSON.stringify([n.enabled, n.server, n.share, n.folder, n.username, n.has_password, nasDraft]);
  if (key === nasKey) return;
  nasKey = key;
  for (const b of document.querySelectorAll("[data-nas-enabled]")) {
    const on = (d.enabled ?? n.enabled) ? "1" : "0";
    b.classList.toggle("on", b.dataset.nasEnabled === on);
  }
  $("nas-fields").innerHTML = NAS_FIELDS.map(([key, label, hint]) => {
    let shown;
    if (key === "password") shown = d.password ? "•".repeat(d.password.length) : n.has_password ? "••••••• (saved)" : "";
    else shown = d[key] ?? n[key];
    return `<button data-nas-field="${key}"><label>${label}</label>
              <span class="${shown ? "" : "empty"}">${escapeHtml(shown || hint || "not set")}</span></button>`;
  }).join("");
  $("nas-save").disabled = !nasDraft;
}

// ------------------------------------------------------------- Wi-Fi (Settings > Data)
// hamish/wifi/service.py scans and joins; this draws the list. Tap a network:
// join it (a new one with a lock asks for its password on the keyboard below),
// or forget it. Joining and forgetting are locked while driving.
const LOCK_SVG = `<svg class="wifi-lock" viewBox="0 0 24 24" aria-label="needs a password"><path d="M7 10V7a5 5 0 0 1 10 0v3h1a1 1 0 0 1 1 1v9a1 1 0 0 1-1 1H6a1 1 0 0 1-1-1v-9a1 1 0 0 1 1-1h1zm2 0h6V7a3 3 0 0 0-6 0v3z"/></svg>`;
let wifiKey = "";

// Four bars like a phone: more bars = stronger signal
function wifiBars(signal) {
  const n = signal == null ? 0 : signal >= 75 ? 4 : signal >= 50 ? 3 : signal >= 25 ? 2 : 1;
  return `<span class="wifi-bars" aria-hidden="true">${[1, 2, 3, 4].map((i) => `<i class="${i <= n ? "on" : ""}"></i>`).join("")}</span>`;
}

function renderWifi(w) {
  if (w.state === undefined) return;
  $("wifi-status").textContent = !w.available ? "Can't be set up on this computer"
    : w.connected ? `Connected to ${w.connected}` : w.state === "off" ? "Wi-Fi is off" : "Not connected";
  $("wifi-scan").disabled = !!w.scanning || !!w.busy || !w.available;
  $("wifi-scan").textContent = w.scanning ? "Scanning..." : "Scan";
  $("wifi-message").textContent = w.message || "";
  const key = JSON.stringify([w.networks, w.busy, w.scanned]);
  if (key === wifiKey) return;   // only rebuild the list when it changed
  wifiKey = key;
  const nets = w.networks || [];
  $("wifi-list").innerHTML = nets.length ? nets.map((n) => {
    const notes = [n.active ? "Connected" : "", n.saved ? "Saved" : "",
                   n.signal == null && w.scanned ? "Not in range" : "", n.secure ? "" : "Open"].filter(Boolean).join(" · ");
    return `<button class="wifi-net ${n.active ? "active" : ""}" data-wifi="${escapeHtml(n.ssid)}" ${w.busy ? "disabled" : ""}>
        ${wifiBars(n.signal)}<span class="wifi-name">${escapeHtml(n.ssid)}${notes ? `<small>${notes}</small>` : ""}</span>
        ${n.secure ? LOCK_SVG : ""}</button>`;
  }).join("") : `<p class="muted small">Tap Scan to look for networks.</p>`;
}

function wifiTapped(ssid) {
  const n = ((state.wifi || {}).networks || []).find((x) => x.ssid === ssid);
  if (!n) return;
  const join = (password) => send({ cmd: "wifi.connect", ssid, password: password || "" });
  const forget = { label: "Forget", danger: true, action: () => send({ cmd: "wifi.forget", ssid }) };
  if (n.active) return showOverlay(ssid, "Hamish is connected to this network.", [{ label: "Close" }, forget]);
  if (n.saved) {
    return showOverlay(`Join ${ssid}?`, "Hamish already knows this network's password.",
      [{ label: "Cancel" }, forget, { label: "Join", action: () => join("") }]);
  }
  if (!n.secure) {
    return showOverlay(`Join ${ssid}?`, "This network is open: anyone nearby can see what's sent over it.",
      [{ label: "Cancel" }, { label: "Join", action: () => join("") }]);
  }
  openKeyboard(`Password for ${ssid}`, "", true, (password) => join(password));
}

// USB GPS line in Settings > Data: plugged in? satellites? was the clock set from it?
function renderGps(g) {
  if (g.present === undefined) return;
  let text = g.message || "--";
  if (g.present && g.fix) {
    text = g.message || `${g.sats || "Some"} satellites` + (g.clock_set_at ? `, clock set from GPS at ${g.clock_set_at}` : "");
  } else if (g.present) {
    text = `Looking for satellites${g.sats ? ` (${g.sats} seen)` : ""}`;
  }
  $("gps-status").textContent = text;
}

// ------------------------------------------------------------- on-screen keyboard
// A simple touch keyboard: letters, digits and the symbols server names and
// folders need. Done saves the text, Cancel leaves it as it was.
const KB_ROWS = {
  abc: ["1234567890", "qwertyuiop", "asdfghjkl", "zxcvbnm.-_/"],   // . - _ / here too: IPs and folders
  // Wi-Fi passwords can use any of these, so they're all here
  sym: ["1234567890", "-_./\\:@,;", "!#$%&*+=?^", "()[]{}~'\"<>|`"],
};
let kb = null;   // { text, secret, canReveal, shift, mode, done }

function openKeyboard(label, text, secret, done) {
  // secret = shown as dots; a Show key lets the driver check what they typed
  kb = { text: text || "", secret, canReveal: !!secret, shift: false, mode: "abc", done };
  $("kb-label").textContent = label;
  $("keyboard").classList.remove("hidden");
  drawKeyboard();
}

function drawKeyboard() {
  $("kb-input").textContent = kb.secret ? "•".repeat(kb.text.length) : kb.text;
  const key = (ch) => {
    const c = kb.shift ? ch.toUpperCase() : ch;
    return `<button data-kb="${escapeHtml(c)}">${escapeHtml(c)}</button>`;
  };
  const rows = KB_ROWS[kb.mode].map((r) => `<div class="kb-row">${[...r].map(key).join("")}</div>`);
  rows.push(`<div class="kb-row">
      <button class="wide ${kb.shift ? "on" : ""}" data-kb-act="shift">⇧ Shift</button>
      <button class="wide" data-kb-act="mode">${kb.mode === "abc" ? "#+=" : "abc"}</button>
      <button class="space" data-kb=" ">space</button>
      <button class="wide" data-kb-act="back">⌫</button>
      ${kb.canReveal ? `<button class="wide" data-kb-act="reveal">${kb.secret ? "Show" : "Hide"}</button>` : ""}
      <button class="wide" data-kb-act="cancel">Cancel</button>
      <button class="wide done" data-kb-act="done">Done</button></div>`);
  $("kb-keys").innerHTML = rows.join("");
}

function keyboardTap(t) {
  if (t.dataset.kb !== undefined) {
    kb.text += t.dataset.kb;
    kb.shift = false;                      // one capital, like a phone
  } else {
    const act = t.dataset.kbAct;
    if (act === "shift") kb.shift = !kb.shift;
    else if (act === "mode") kb.mode = kb.mode === "abc" ? "sym" : "abc";
    else if (act === "back") kb.text = kb.text.slice(0, -1);
    else if (act === "reveal") kb.secret = !kb.secret;
    else {
      const k = kb;
      kb = null;
      $("keyboard").classList.add("hidden");
      if (act === "done") k.done(k.text);
      return;
    }
  }
  drawKeyboard();
}

// ------------------------------------------------------------- startup screen
let splashState = "waiting";   // waiting -> playing -> finished (once per boot)

// The picture's address changes when a new one is loaded, so the browser
// doesn't keep showing the old one. (The preview passes a data: URL instead.)
function startupImageUrl() {
  const pic = state.startup || {};
  return pic.url || `/startup-image?v=${pic.version || 0}`;
}

function playSplash(style, text, sub, seconds) {
  const el = $("splash");
  // No picture loaded yet: fall back to the light beam with the name
  if (style === "image" && !(state.startup || {}).has_image) style = "animated";
  if (style === "image") $("splash-img").src = startupImageUrl();
  el.style.setProperty("--d", seconds || 3);
  $("splash-word").textContent = text || "";
  $("splash-sub").textContent = sub || "";
  el.className = "";
  void el.offsetWidth;            // restart the CSS animations
  el.classList.add(style);
  el.classList.remove("hidden");
  splashState = "playing";
  clearTimeout(playSplash.timer);
  playSplash.timer = setTimeout(endSplash, (seconds || 3) * 1000);
}

function endSplash() {
  if (splashState === "finished") return;
  splashState = "finished";
  $("splash").classList.add("done");                       // fade out
  setTimeout(() => $("splash").classList.add("hidden"), 600);
}

function checkSplash() {
  // Reversing at start-up: drop the splash at once so the camera shows straight away
  if (state.camera && state.camera.active) { clearTimeout(playSplash.timer); return endSplash(); }
  if (splashState !== "waiting" || !state.settings) return;
  const s = state.settings;
  if (s.startup_style === "off") return endSplash();
  playSplash(s.startup_style, s.startup_text, s.startup_subtext, s.startup_seconds);
}

function renderUpdate(u) {
  $("upd-current").textContent = u.current || "-";
  $("upd-previous").textContent = u.previous || "none";
  $("upd-available").textContent = u.available ? `${u.available} (${u.source})` : "none";
  $("upd-message").textContent = u.message || "";
  $("upd-message").classList.toggle("error", u.status === "error");
  const busy = ["checking", "downloading", "installing", "restarting"].includes(u.status);
  $("upd-check").disabled = busy;
  $("upd-install").disabled = busy || !u.available;
  $("upd-install").textContent = u.available ? `Install ${u.available}` : "Install";
  $("upd-rollback").disabled = busy || !u.previous;
  $("upd-badge").classList.toggle("hidden", !u.available);  // dot on the gear icon
}

// ------------------------------------------------------------- wheel buttons
// Settings > Wheel: the learned buttons, and while learning, the actions to
// give the button being held (hamish/wheel.py)
function renderWheel(w) {
  const buttons = w.buttons || [];
  $("wheel-list").innerHTML = buttons.length
    ? buttons.map((b, i) =>
        `<div><label>Wire ${b.wire} at ${b.reading}</label><span>${b.label}
           <button class="pill danger" data-wheel-forget="${i}">Forget</button></span></div>`).join("")
    : `<div><label>No buttons learned yet</label><span></span></div>`;
  let message = w.message || "";
  if (w.learning && w.captured) message = `Button held (wire ${w.captured.wire}, reading ${w.captured.reading}). What should it do?`;
  $("wheel-message").textContent = message;
  // The action choices only show while a held button is waiting for one
  const picking = Boolean(w.learning && w.captured);
  $("wheel-actions").classList.toggle("hidden", !picking);
  if (picking) {
    $("wheel-actions").innerHTML = (w.actions || []).map(([key, label]) =>
      `<button class="pill" data-wheel-action="${key}">${label}</button>`).join("") +
      `<button class="pill" data-wheel-action="none">Nothing</button>`;
  }
  $("wheel-learn").classList.toggle("hidden", Boolean(w.learning));
  $("wheel-done").classList.toggle("hidden", !w.learning);
}

// ------------------------------------------------------------------ overlay
function showOverlay(title, text, buttons) {
  $("overlay-title").textContent = title;
  $("overlay-text").textContent = text;
  const box = $("overlay-buttons");
  box.innerHTML = "";
  for (const b of buttons) {
    const el = document.createElement("button");
    el.textContent = b.label;
    if (b.danger) el.className = "danger";
    el.onclick = () => { hideOverlay(); if (b.action) b.action(); };
    box.appendChild(el);
  }
  $("overlay").classList.remove("hidden");
}
function hideOverlay() {
  $("overlay").classList.add("hidden");
  delete $("overlay").dataset.kind;
}

// ==================================================================== phone
// Hands-free calls over Bluetooth (works without CarPlay). The Pi does the
// calling; this page only shows the keypad, lists and the call card.
let phoneTab = "keypad";     // which tab of the Phone screen is showing
let dialed = "";             // number typed on the keypad (not sent until Call)
let callKeysOpen = false;    // keypad shown inside the call card?
let phoneListKey = "";       // only rebuild the long lists when they change
const KEYS = [["1", ""], ["2", "ABC"], ["3", "DEF"], ["4", "GHI"], ["5", "JKL"], ["6", "MNO"],
              ["7", "PQRS"], ["8", "TUV"], ["9", "WXYZ"], ["*", ""], ["0", "+"], ["#", ""]];
const CALL_STATES = { incoming: "Incoming call", waiting: "Call waiting", dialing: "Calling…",
                      alerting: "Ringing…", held: "On hold" };
const RECENT_KIND = { missed: "Missed", received: "Incoming", dialed: "Outgoing" };

// "+13125550142" -> "(312) 555-0142" for US numbers; anything else as it came
function prettyNumber(n) {
  const d = String(n || "").replace(/[^0-9]/g, "");
  const ten = d.length === 11 && d[0] === "1" ? d.slice(1) : d;
  if (ten.length === 10 && !/[*#]/.test(n)) return `(${ten.slice(0, 3)}) ${ten.slice(3, 6)}-${ten.slice(6)}`;
  return n || "";
}

// A contact's name for a number (matches the last 10 digits, like the Pi does)
function contactName(p, number) {
  const tail = String(number || "").replace(/[^0-9]/g, "").slice(-10);
  if (!tail) return "";
  const hit = (p.contacts || []).find((c) => c.numbers.some((n) => n.replace(/[^0-9]/g, "").slice(-10) === tail));
  return hit ? hit.name : "";
}

// "2026-12-17T08:05:00" -> "8:05 AM" today, else "Dec 16"
function shortWhen(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  if (isNaN(d)) return "";
  return d.toDateString() === new Date().toDateString()
    ? d.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })
    : d.toLocaleDateString([], { month: "short", day: "numeric" });
}

function keypadHtml(attr) {
  return KEYS.map(([k, letters]) => `<button ${attr}="${k}"><b>${k}</b><small>${letters}</small></button>`).join("");
}

function renderPhone(p) {
  $("phone-none").classList.toggle("hidden", !!p.connected);
  $("phone-main").classList.toggle("hidden", !p.connected);
  if (!p.connected) return;
  $("phone-device").textContent = p.device ? `Connected: ${p.device}` : "";
  $("phone-message").textContent = p.message || (p.syncing ? "Getting contacts from the phone…" : "");
  $("phone-sync").disabled = !!p.syncing;

  // Tabs along the top (built once)
  const tabs = [["keypad", "Keypad"], ["recents", "Recents"], ["contacts", "Contacts"]];
  const tabHtml = tabs.map(([v, label]) =>
    `<button data-phone-tab="${v}" class="${v === phoneTab ? "on" : ""}">${label}</button>`).join("");
  if ($("phone-tabs").innerHTML !== tabHtml) $("phone-tabs").innerHTML = tabHtml;
  $("phone-keypad").classList.toggle("hidden", phoneTab !== "keypad");
  $("phone-recents").classList.toggle("hidden", phoneTab !== "recents");
  $("phone-contacts").classList.toggle("hidden", phoneTab !== "contacts");

  // Keypad: the typed number, and whose it is if it's in the contacts
  if (!$("dial-keys").innerHTML) $("dial-keys").innerHTML = keypadHtml("data-digit");
  $("dial-number").textContent = prettyNumber(dialed);
  $("dial-name").textContent = contactName(p, dialed);
  $("dial-call").disabled = !dialed;
  $("dial-back").classList.toggle("hidden", !dialed);

  // Recents and Contacts can be long: only rebuild them when they change
  const key = JSON.stringify([p.recents, p.contacts]);
  if (key === phoneListKey) return;
  phoneListKey = key;
  const recents = p.recents || [];
  $("phone-recents").innerHTML = recents.length
    ? recents.map((r) => `<li><button class="phone-row ${r.kind === "missed" ? "missed" : ""}" data-dial="${escapeHtml(r.number)}">
        <span><b>${escapeHtml(r.name || prettyNumber(r.number))}</b>
          <small class="muted">${RECENT_KIND[r.kind] || ""}${r.name ? " · " + escapeHtml(prettyNumber(r.number)) : ""}</small></span>
        <span class="muted small">${shortWhen(r.when)}</span></button></li>`).join("")
    : `<li class="muted empty">No recent calls yet.</li>`;
  // Contacts: one button per number (a contact may have mobile + work)
  const contacts = p.contacts || [];
  $("phone-contacts").innerHTML = contacts.length
    ? contacts.map((c) => `<li class="contact"><b>${escapeHtml(c.name)}</b><span>${
        c.numbers.map((n) => `<button class="pill" data-dial="${escapeHtml(n)}">${escapeHtml(prettyNumber(n))}</button>`).join("")
      }</span></li>`).join("")
    : `<li class="muted empty">No contacts yet. Tap "Sync contacts", then allow contact sharing on the phone.</li>`;
}

// The call card over every screen: ringing, calling, or talking
function renderCall(p) {
  const calls = p.calls || [];
  $("call").classList.toggle("hidden", !calls.length);
  if (!calls.length) { callKeysOpen = false; return; }
  // Show the call that matters most: a new one ringing, else the one in progress
  const ringing = calls.find((c) => c.state === "incoming" || c.state === "waiting");
  const main = calls.find((c) => ["active", "dialing", "alerting"].includes(c.state)) || calls[0];
  const shown = ringing && ringing.state === "incoming" ? ringing : main;
  $("call-name").textContent = shown.name || prettyNumber(shown.number) || "Unknown caller";
  let status = shown.state === "active" && shown.since
    ? fmtTime(Date.now() / 1000 - shown.since)
    : CALL_STATES[shown.state] || "";
  if (shown.name && shown.number) status += ` · ${prettyNumber(shown.number)}`;
  if (ringing && ringing !== shown) status += ` · ${ringing.name || prettyNumber(ringing.number)} is calling`;
  $("call-state").textContent = status;
  $("call").classList.toggle("ringing", shown.state === "incoming");

  // Buttons: Decline + Answer while ringing; Mute, Keypad, End during a call
  const btns = [];
  if (shown.state === "incoming") {
    btns.push(`<button class="round end" data-cmd="phone.hangup" aria-label="Decline">${PHONE_DOWN}</button>`,
              `<button class="round answer" data-cmd="phone.answer" aria-label="Answer">${PHONE_UP}</button>`);
  } else {
    btns.push(`<button class="round ${p.muted ? "on" : ""}" data-cmd="phone.mute" aria-label="Mute">${MIC}</button>`,
              `<button class="round ${callKeysOpen ? "on" : ""}" id="call-keys-btn" aria-label="Keypad">${DOTS}</button>`);
    if (ringing) btns.push(`<button class="round answer" data-cmd="phone.answer" aria-label="Answer the waiting call">${PHONE_UP}</button>`);
    btns.push(`<button class="round end" data-cmd="phone.hangup" aria-label="End call">${PHONE_DOWN}</button>`);
  }
  // Only rebuild the buttons when they really change. (Comparing with
  // innerHTML doesn't work: the browser rewrites the SVG icons slightly, so
  // the buttons were rebuilt on every update and a slow tap never landed.)
  const html = btns.join("");
  if ($("call-buttons").dataset.html !== html) {
    $("call-buttons").innerHTML = html;
    $("call-buttons").dataset.html = html;
  }
  if (!$("call-keys").innerHTML) $("call-keys").innerHTML = keypadHtml("data-tone");
  $("call-keys").classList.toggle("hidden", !callKeysOpen || shown.state === "incoming");
}
// Call card icons
const PHONE_UP = `<svg viewBox="0 0 24 24"><path d="M6.6 10.8a15.1 15.1 0 0 0 6.6 6.6l2.2-2.2a1 1 0 0 1 1-.25 11.4 11.4 0 0 0 3.6.57 1 1 0 0 1 1 1V20a1 1 0 0 1-1 1A17 17 0 0 1 3 4a1 1 0 0 1 1-1h3.5a1 1 0 0 1 1 1c0 1.25.2 2.45.57 3.57a1 1 0 0 1-.25 1z"/></svg>`;
const PHONE_DOWN = `<svg viewBox="0 0 24 24"><path d="M12 9c-1.6 0-3.15.25-4.6.72v3.1a1 1 0 0 1-.56.9 11.5 11.5 0 0 0-2.66 1.85 1 1 0 0 1-1.41 0L.29 13.08a1 1 0 0 1 0-1.41A16.9 16.9 0 0 1 12 7c4.5 0 8.6 1.76 11.71 4.67a1 1 0 0 1 0 1.41l-2.48 2.49a1 1 0 0 1-1.41 0 11.3 11.3 0 0 0-2.67-1.85 1 1 0 0 1-.56-.9v-3.1A15 15 0 0 0 12 9z"/></svg>`;
const MIC = `<svg viewBox="0 0 24 24"><path d="M12 14a3 3 0 0 0 3-3V5a3 3 0 0 0-6 0v6a3 3 0 0 0 3 3zm5-3a5 5 0 0 1-10 0H5a7 7 0 0 0 6 6.92V21h2v-3.08A7 7 0 0 0 19 11h-2z"/></svg>`;
const DOTS = `<svg viewBox="0 0 24 24"><path d="M6 4a2 2 0 1 0 0 4 2 2 0 0 0 0-4zm6 0a2 2 0 1 0 0 4 2 2 0 0 0 0-4zm6 0a2 2 0 1 0 0 4 2 2 0 0 0 0-4zM6 10a2 2 0 1 0 0 4 2 2 0 0 0 0-4zm6 0a2 2 0 1 0 0 4 2 2 0 0 0 0-4zm6 0a2 2 0 1 0 0 4 2 2 0 0 0 0-4zM12 16a2 2 0 1 0 0 4 2 2 0 0 0 0-4z"/></svg>`;

// The call timer ticks every second even when nothing else changes
setInterval(() => { if ((state.phone || {}).calls?.length) renderCall(state.phone); }, 1000);

function escapeHtml(s) {
  return String(s ?? "").replace(/[&<>"']/g, (ch) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[ch]));
}

// ==================================================================== taps
document.addEventListener("click", (event) => {
  const t = event.target.closest("button, li[data-index]");
  if (!t) return;
  const c = state.climate || {};

  // ---- Climate dial screen tiles (A/C, recirculate, vent modes, ...)
  if (t.dataset.clim) return climateTileTapped(t.dataset.clim);

  // ---- Wi-Fi list (Settings > Data)
  if (t.dataset.wifi !== undefined) return wifiTapped(t.dataset.wifi);

  // ---- Live warnings: X on the banner or OK on the red card = "I've seen it"
  if (t.dataset.ack) return send({ cmd: "alerts.ack", id: t.dataset.ack });

  // ---- Phone screen and call card
  if (t.dataset.phoneTab) { phoneTab = t.dataset.phoneTab; return renderPhone(state.phone || {}); }
  if (t.dataset.digit) {
    if (dialed.length < 30) dialed += t.dataset.digit;
    return renderPhone(state.phone || {});
  }
  if (t.id === "dial-back") { dialed = dialed.slice(0, -1); return renderPhone(state.phone || {}); }
  if (t.id === "dial-call") {
    if (dialed) send({ cmd: "phone.dial", number: dialed });
    dialed = "";
    return renderPhone(state.phone || {});
  }
  if (t.dataset.dial) return send({ cmd: "phone.dial", number: t.dataset.dial });
  if (t.dataset.tone) return send({ cmd: "phone.key", key: t.dataset.tone });
  if (t.id === "call-keys-btn") { callKeysOpen = !callKeysOpen; return renderCall(state.phone || {}); }

  if (t.dataset.wheelAction) return send({ cmd: "wheel.assign", action: t.dataset.wheelAction });
  if (t.dataset.wheelForget) return send({ cmd: "wheel.forget", index: Number(t.dataset.wheelForget) });

  const st = state.settings || {};
  if (t.dataset.tab) {
    // Settings tabs only change what's shown, so they work while driving
    for (const b of document.querySelectorAll("[data-tab]")) b.classList.toggle("active", b === t);
    for (const p of document.querySelectorAll(".tab-panel")) p.classList.toggle("hidden", p.dataset.panel !== t.dataset.tab);
    // Opening the Data tab looks for Wi-Fi networks straight away (just looking, so fine while driving)
    if (t.dataset.tab === "data" && !(state.wifi || {}).scanning) send({ cmd: "wifi.scan" });
    return;
  }
  if (t.id === "startup-preview") {
    const s = state.settings || {};
    return playSplash(s.startup_style === "off" ? "animated" : s.startup_style, s.startup_text, s.startup_subtext,
                      s.startup_seconds);
  }
  if (t.dataset.preset) return send({ cmd: "settings.set", key: "eq_preset", value: t.dataset.preset });
  // On-screen keyboard keys
  if (t.dataset.kb !== undefined || t.dataset.kbAct) return keyboardTap(t);
  // Settings > Data: tap a field to type it, On/Off, Save
  if (t.dataset.nasField) {
    const key = t.dataset.nasField, [, label] = NAS_FIELDS.find(([k]) => k === key);
    const n = state.nas || {}, current = (nasDraft || {})[key] ?? (key === "password" ? "" : n[key]);
    return openKeyboard(label, current, key === "password", (text) => {
      nasDraft = { ...(nasDraft || {}), [key]: text };
      renderNas(n);
    });
  }
  if (t.dataset.nasEnabled !== undefined) {
    nasDraft = { ...(nasDraft || {}), enabled: t.dataset.nasEnabled === "1" };
    return renderNas(state.nas || {});
  }
  if (t.id === "nas-save" && nasDraft) {
    send({ cmd: "nas.save", values: nasDraft });
    nasDraft = null;
    return;
  }
  // Towing mode on/off (allowed while driving: it's one tap)
  if (t.id === "fuel-towing") {
    return send({ cmd: "settings.set", key: "towing", value: !(state.settings || {}).towing });
  }
  if (t.id === "fuel-reset") {
    return showOverlay("Reset the trip?", "Trip miles and MPG go back to zero. The average and range are not affected.",
      [{ label: "Cancel" }, { label: "Reset", action: () => send({ cmd: "fuel.reset_trip" }) }]);
  }
  if (t.id === "theme-new") return openEditor(null);
  if (t.id === "bright-btn") { $("bright-pop").classList.toggle("hidden"); return renderBrightness(); }
  if (t.id === "br-done") { $("bright-pop").classList.add("hidden"); return; }
  if (t.dataset.brightFollow) {
    return send({ cmd: "settings.set", key: "brightness_follow_dash", value: t.dataset.brightFollow === "true" });
  }
  if (t.id === "cam-cog") {
    guideDraft = { ...(st.camera_guides || {}) };
    $("cam-settings").classList.remove("hidden");
    return renderCamera();
  }
  if (t.id === "cg-done") { guideDraft = null; $("cam-settings").classList.add("hidden"); return renderCamera(); }
  if (t.id === "cg-reset") {
    guideDraft = { show: true, follow: true, flip: false, up: 0, width: 100, shift: 0 };
    saveGuides(); return renderCamera();
  }
  if (t.dataset.guide) {
    guideDraft = { ...(guideDraft || st.camera_guides), [t.dataset.guide]: t.dataset.value === "true" };
    saveGuides(); return renderCamera();
  }
  if (t.dataset.source) return send({ cmd: "music.source", name: t.dataset.source });
  if (t.dataset.radioStep) return send({ cmd: "radio.step", dir: Number(t.dataset.radioStep) });
  if (t.dataset.radioFreq) return send({ cmd: "radio.tune", freq: Number(t.dataset.radioFreq) });
  if (t.id === "tiles-edit") {
    // Open/close the tile checklist (the fault codes hide while it's open)
    const open = $("tiles-picker").classList.toggle("hidden") === false;
    $("codes-box").classList.toggle("hidden", open);
    t.textContent = open ? "Done" : "Choose data";
    return renderCar(state.car || {}, state.codes || {});
  }
  if (t.dataset.tile) {
    return send({ cmd: "settings.set", key: "car_tiles", value: toggleInList(st.car_tiles || [], t.dataset.tile) });
  }
  if (t.dataset.panelItem) {
    return send({ cmd: "settings.set", key: "panel_items", value: toggleInList(st.panel_items || [], t.dataset.panelItem) });
  }
  if (t.dataset.themeSlot) { themeSlot = t.dataset.themeSlot; return renderSettings(st); }
  if (t.dataset.themeId) {
    // Tap a custom theme that's already on = edit it; otherwise switch to it.
    // The Day/Night picker says which setting it changes.
    const key = themeSlot === "night" ? "night_theme" : "theme";
    if (t.dataset.themeId === st[key] && t.dataset.themeId.startsWith("custom-")) return openEditor(st[key]);
    return send({ cmd: "settings.set", key, value: t.dataset.themeId });
  }
  if (t.dataset.slot) { editor.slot = t.dataset.slot; return drawEditor(); }
  if (t.id === "te-cancel") return closeEditor();
  if (t.id === "te-save" || t.id === "te-save-new") {
    const id = t.id === "te-save" ? editor.id : null;   // null = add as a new theme
    send({ cmd: "settings.save_theme", colors: editor.colors, slot: themeSlot, ...(id ? { id } : {}) });
    return closeEditor();
  }
  if (t.id === "te-delete") {
    const id = editor.id;
    return showOverlay("Delete this theme?", "The screen goes back to the default theme if it was in use.",
      [{ label: "Cancel" }, { label: "Delete", danger: true, action: () => { send({ cmd: "settings.delete_theme", id }); closeEditor(); } }]);
  }
  if (t.id === "startup-load") return send({ cmd: "startup.load_image" });
  if (t.id === "startup-text" || t.id === "startup-subtext") {
    // Type the startup words with the on-screen keyboard (20 letters max)
    const key = t.id === "startup-text" ? "startup_text" : "startup_subtext";
    return openKeyboard(key === "startup_text" ? "Startup name" : "Second line", st[key] || "", false,
                        (text) => send({ cmd: "settings.set", key, value: text }));
  }
  if (t.dataset.set) {
    // Numbers (like startup length) go back as numbers, not text
    const v = t.dataset.set === "startup_seconds" ? Number(t.dataset.value) : t.dataset.value;
    return send({ cmd: "settings.set", key: t.dataset.set, value: v });
  }
  if (t.dataset.move !== undefined) {
    const order = [...st.app_order], i = Number(t.dataset.move), j = i + Number(t.dataset.dir);
    [order[i], order[j]] = [order[j], order[i]];
    return send({ cmd: "settings.set", key: "app_order", value: order });
  }

  // CarPlay "exit full screen" / "full screen" button
  if (t.id === "cp-size") return send({ cmd: "carplay.full", on: !(state.carplay || {}).full });
  if (t.dataset.view) send({ cmd: "view.set", view: t.dataset.view });
  else if (t.dataset.cmd) send({ cmd: t.dataset.cmd });
  else if (t.dataset.sim) send({ cmd: t.dataset.sim, ...(t.dataset.dir ? { dir: t.dataset.dir } : {}) });
  else if (t.dataset.index !== undefined) send({ cmd: "music.play", index: Number(t.dataset.index) });
  else if (t.dataset.fan) send({ cmd: "climate.set", name: "fan", value: (c.fan || 0) + Number(t.dataset.fan) });
  else if (t.dataset.vol) send({ cmd: "music.volume", value: ((state.music || {}).volume || 0) + Number(t.dataset.vol) });
  else if (t.dataset.temp) {
    const step = Number(t.dataset.temp);
    if (c.auto) send({ cmd: "climate.setpoint", value: (c.setpoint_f || 72) + step });
    else send({ cmd: "climate.set", name: "blend", value: (c.blend ?? 50) + step * 10 });
  }
  else if (t.id === "btn-auto") send({ cmd: "climate.auto", on: !c.auto });
  else if (t.id === "btn-ac") send({ cmd: "climate.set", name: "ac", value: !c.ac });
  else if (t.id === "btn-defrost") send({ cmd: "climate.defrost" });
  else if (t.id === "btn-rdef") send({ cmd: "climate.set", name: "rear_defrost", value: !c.rear_defrost });
  else if (t.id === "btn-recirc") send({ cmd: "climate.set", name: "recirc", value: !c.recirc });
  else if (t.id === "btn-mode") {
    // Cycle through the vent modes (defrost has its own button)
    const order = MODES.slice(0, 4);
    const next = order[(order.indexOf(c.mode) + 1) % order.length];
    send({ cmd: "climate.set", name: "mode", value: next });
  }
  else if (t.id === "upd-install") {
    showOverlay(`Install ${(state.update || {}).available}?`,
      "The screen restarts when it's done (about a minute). Stay parked with the key on.",
      [{ label: "Cancel" }, { label: "Install", action: () => send({ cmd: "update.install" }) }]);
  }
  else if (t.id === "upd-rollback") {
    showOverlay(`Go back to ${(state.update || {}).previous}?`, "The screen restarts with the previous version.",
      [{ label: "Cancel" }, { label: "Go back", danger: true, action: () => send({ cmd: "update.rollback" }) }]);
  }
  else if (t.id === "clear-codes") {
    // Ask first: clearing codes also resets the emissions readiness checks
    showOverlay(
      "Clear fault codes?",
      "This turns off the check engine light and resets emissions readiness. Only do this after fixing the problem. If the car refuses, try again with the engine off and the key on.",
      [{ label: "Cancel" }, { label: "Clear codes", danger: true, action: () => send({ cmd: "codes.clear" }) }]
    );
  }
});

// Clock in the status panel
setInterval(() => {
  $("clock").textContent = new Date().toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
}, 1000);

connect();
