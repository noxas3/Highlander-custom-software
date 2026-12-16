/*
  Browser-only stand-in for the head unit program, used by the one-file
  preview page (tools/build_preview.py). It pretends to be the WebSocket
  to the Pi: it runs a small pretend car inside the page and answers the
  screen's commands, so the real ui/app.js can run with no Pi and no Python.

  It's a simplified copy of hamish/sim/world.py and the services; the real
  logic (and its tests) is the Python code.
*/
(() => {
  "use strict";

  // ------------------------------------------------------------ pretend data
  const DTC = { P0455: "EVAP large leak (check gas cap)", P0128: "Coolant below thermostat temperature" };
  const LIB = [
    ["Open Road", "The Highlanders", 214], ["Night Drive", "Neon Coast", 251],
    ["Coastal Highway", "Neon Coast", 198], ["Mile Marker 42", "Gravel & Dust", 187],
    ["Rearview", "Gravel & Dust", 232], ["Hamish", "The Highlanders", 205],
    ["Sunset Exit", "Analog Weather", 263], ["Cruise Control", "Analog Weather", 221],
  ].map(([title, artist, duration]) => ({ title, artist, duration, album: "Demo" }));

  const S = {
    car: { online: true, speed_mph: 0, rpm: 700, coolant_f: 60, battery_v: 14.1, ambient_f: 88,
           intake_f: 98, throttle_pct: 0, fuel_pct: 64, load_pct: 15 },
    codes: { stored: [{ code: "P0455", text: DTC.P0455 }], pending: [{ code: "P0128", text: DTC.P0128 }],
             mil: true, busy: false, message: "Checked just now" },
    climate: { enabled: false, link: true, auto: false, setpoint_f: 72, fan: 0, blend: 50, mode: "face",
               ac: false, recirc: false, rear_defrost: false, rear: false, cabin_f: 95, humidity_pct: 55,
               vent_f: 88, bypass: false },
    io: { acc: true, reverse: false },
    camera: { active: false, reason: "" },
    carplay: { available: false },
    music: { library: LIB, index: 0, playing: false, position: 0, volume: 40,
             title: LIB[0].title, artist: LIB[0].artist, duration: LIB[0].duration },
    power: { state: "on", seconds_left: null },
    ui: { view: "music", simulate: true },
    update: { current: "v0.1.0", previous: null, available: null, source: null, status: "idle", message: "" },
  };

  // Equalizer presets (same numbers as hamish/settings/equalizer.py)
  const PRESETS = {
    "Flat": [0, 0, 0, 0, 0, 0, 0, 0, 0, 0], "Bass boost": [6, 5, 4, 2, 0, 0, 0, 0, 0, 0],
    "Road noise": [3, 3, 1, 0, -1, 0, 1, 2, 3, 2], "Vocal": [-2, -2, -1, 0, 2, 4, 4, 2, 0, -1],
    "Treble": [0, 0, 0, 0, 0, 0, 2, 4, 5, 6], "Loudness": [5, 4, 2, 0, -1, 0, 0, 2, 4, 4],
  };
  const LAYOUT_DEFAULTS = { panel_side: "right", status_panel: "show", panel_width: "normal", bar_size: "normal",
                            app_order: ["carplay", "music", "camera", "car", "system"] };
  S.settings = { locked: false, message: "", presets: Object.keys(PRESETS),
                 bands: ["31", "63", "125", "250", "500", "1k", "2k", "4k", "8k", "16k"],
                 eq_preset: "Flat", eq_gains: PRESETS.Flat, theme: "midnight", volume_mode: "fixed", startup_volume: 40,
                 startup_style: "animated", startup_text: "HAMISH", startup_subtext: "the Highlander", custom_themes: [], ...structuredClone(LAYOUT_DEFAULTS) };

  // The preview starts parked; "Resume drive loop" starts the pretend drive
  let t = 0, manualGear = true, gear = "P", linger = 0, countdown = 0;
  const later = (ms, fn) => setTimeout(() => { fn(); push(); }, ms);

  // --------------------------------------------------------------- the car
  function tick(dt) {
    t += dt;
    const c = S.car, cl = S.climate;
    // 4-minute drive loop: park, reverse out of the driveway, then town driving
    if (!manualGear && S.io.acc) {
      const k = t % 240;
      if (k < 15) { gear = "P"; c.speed_mph = 0; }
      else if (k < 25) { gear = "R"; c.speed_mph = 3; }
      else if (k < 30) { gear = "P"; c.speed_mph = 0; }
      else { gear = "D"; c.speed_mph = Math.max(0, 22 + 24 * Math.sin((k - 30) / 18) - 3); }
    }
    if (!S.io.acc) { gear = "P"; c.speed_mph = 0; }
    c.online = S.io.acc;
    c.rpm = S.io.acc ? Math.round(700 + c.speed_mph * (gear === "D" ? 38 : 60)) : 0;
    c.coolant_f += (195 - c.coolant_f) * 0.005 * dt;
    c.throttle_pct = Math.round(Math.min(100, c.speed_mph * 0.8 + (c.speed_mph ? 8 : 0)));
    c.load_pct = Math.round(Math.min(100, c.throttle_pct * 1.2 + 15));

    // reverse -> camera, and it lingers 3 s after
    const rev = gear === "R";
    if (rev !== S.io.reverse) S.io.reverse = rev;
    if (rev) { S.camera = { active: true, reason: "reverse" }; linger = 3; }
    else if (S.camera.reason === "reverse" && (linger -= dt) <= 0) {
      S.camera = { active: S.ui.view === "camera", reason: S.ui.view === "camera" ? "manual" : "" };
    }

    // cabin air (very simple), plus a rough AUTO when climate is switched on
    if (cl.enabled && cl.auto) autoStep();
    const airflow = cl.fan / 7, inlet = cl.recirc ? cl.cabin_f : c.ambient_f;
    const cold = cl.ac ? Math.min(inlet, 40) : inlet, hot = Math.max(cold, c.coolant_f - 15);
    cl.vent_f = cold + (hot - cold) * cl.blend / 100;
    cl.cabin_f += (0.006 * airflow * (cl.vent_f - cl.cabin_f) + 0.001 * (c.ambient_f - cl.cabin_f) + 0.006) * dt;

    // music progress
    const m = S.music;
    if (m.playing) { m.position += dt; if (m.position >= m.duration) play(m.index + 1); }

    // settings lock while moving
    S.settings.locked = c.online && c.speed_mph > 0;

    // key-off countdown
    if (S.power.state === "shutting_down") {
      countdown -= dt;
      S.power.seconds_left = Math.max(0, Math.round(countdown));
      if (countdown <= 0) S.power = { state: "off", seconds_left: 0 };
    }
  }

  function autoStep() {
    const cl = S.climate, err = cl.setpoint_f - cl.cabin_f, size = Math.abs(err);
    const target = Math.max(40, Math.min(140, cl.setpoint_f + 3 * err));
    cl.blend = Math.round(Math.max(0, Math.min(100, cl.blend + 0.06 * (target - cl.vent_f))));
    cl.fan = size < 1.5 ? 2 : size < 4 ? 3 : size < 8 ? 5 : 7;
    if (cl.mode !== "defrost") cl.mode = target > cl.cabin_f + 10 ? "feet" : target < cl.cabin_f - 5 ? "face" : "bilevel";
    cl.ac = target < cl.cabin_f - 2;
  }

  function play(i) {
    const m = S.music, n = LIB.length;
    m.index = ((i % n) + n) % n;
    Object.assign(m, { playing: true, position: 0, title: LIB[m.index].title,
                       artist: LIB[m.index].artist, duration: LIB[m.index].duration });
  }

  // ------------------------------------------------------- screen commands
  function handle(cmd) {
    const cl = S.climate, m = S.music;
    switch (cmd.cmd) {
      case "view.set":
        S.ui.view = cmd.view;
        if (cmd.view === "camera") S.camera = { active: true, reason: "manual" };
        else if (S.camera.reason === "manual") S.camera = { active: false, reason: "" };
        break;
      case "music.play": cmd.index === undefined ? (m.playing = true) : play(cmd.index); break;
      case "music.toggle": m.playing = !m.playing; break;
      case "music.next": play(m.index + 1); break;
      case "music.prev": m.position > 3 ? (m.position = 0) : play(m.index - 1); break;
      case "music.volume": m.volume = Math.max(0, Math.min(100, cmd.value)); break;
      case "codes.read":
        S.codes.busy = true; later(800, () => Object.assign(S.codes, { busy: false, message: "Checked just now" }));
        break;
      case "codes.clear":
        if (S.car.speed_mph > 0) { S.codes.message = "Stop the car before clearing codes"; break; }
        Object.assign(S.codes, { stored: [], pending: [], mil: false, message: "Codes cleared" });
        break;
      case "climate.set":
        if (!cl.enabled) break;
        cl[cmd.name] = cmd.name === "fan" ? Math.max(0, Math.min(7, cmd.value))
                     : cmd.name === "blend" ? Math.max(0, Math.min(100, cmd.value)) : cmd.value;
        break;
      case "climate.auto": if (cl.enabled) cl.auto = cmd.on; break;
      case "climate.setpoint": cl.setpoint_f = Math.max(60, Math.min(85, cmd.value)); break;
      case "climate.defrost":
        if (cl.enabled) { cl.mode = cl.mode === "defrost" ? "face" : "defrost"; if (cl.mode === "defrost") { cl.ac = true; cl.fan = Math.max(cl.fan, 4); } }
        break;
      case "update.check":
        S.update.status = "checking"; S.update.message = "Checking for updates...";
        later(1200, () => Object.assign(S.update, { status: "idle", available: "v0.2.0", source: "GitHub",
          message: "v0.2.0 is ready to install (from GitHub). (Preview: pretend update)" }));
        break;
      case "update.install": {
        const u = S.update, v = u.available;
        const steps = [["downloading", `Downloading ${v} from GitHub...`], ["checking", `Checking ${v}...`],
                       ["restarting", `Installed ${v}. Restarting...`]];
        steps.forEach(([status, message], i) => later(900 * (i + 1), () => Object.assign(u, { status, message })));
        later(900 * 4 + 500, () => Object.assign(u, { previous: u.current, current: v, available: null, status: "idle",
          message: `Now running ${v}` }));
        break;
      }
      case "update.rollback":
        if (S.update.previous) Object.assign(S.update, { current: S.update.previous, previous: S.update.current,
          message: "Went back to the previous version" });
        break;
      case "settings.set": {
        const st = S.settings;
        if (st.locked) { st.message = "Settings are locked while driving"; break; }
        st.message = "";
        if (cmd.key === "eq_preset") { st.eq_preset = cmd.value; st.eq_gains = [...PRESETS[cmd.value]]; }
        else if (cmd.key === "eq_gains") {
          st.eq_gains = cmd.value.map((g) => Math.max(-12, Math.min(12, g)));
          const match = Object.keys(PRESETS).find((p) => PRESETS[p].join() === st.eq_gains.join());
          st.eq_preset = match || "Custom";
        } else st[cmd.key] = cmd.value;
        break;
      }
      case "settings.save_theme": {   // same rules as SettingsService.save_theme
        const st = S.settings;
        if (st.locked) { st.message = "Settings are locked while driving"; break; }
        const old = st.custom_themes.find((x) => x.id === cmd.id);
        if (old) { old.colors = { ...cmd.colors }; st.theme = old.id; break; }
        let n = 1; while (st.custom_themes.some((x) => x.id === `custom-${n}`)) n++;
        if (n > 8) { st.message = "up to 8 custom themes"; break; }
        st.custom_themes = [...st.custom_themes, { id: `custom-${n}`, name: `Custom ${n}`, colors: { ...cmd.colors } }];
        st.theme = `custom-${n}`;
        break;
      }
      case "settings.delete_theme": {
        const st = S.settings;
        if (st.locked) { st.message = "Settings are locked while driving"; break; }
        st.custom_themes = st.custom_themes.filter((x) => x.id !== cmd.id);
        if (st.theme === cmd.id) st.theme = "midnight";
        break;
      }
      case "settings.reset_layout":
        if (!S.settings.locked) Object.assign(S.settings, structuredClone(LAYOUT_DEFAULTS));
        break;
      case "sim.reverse":
        manualGear = true; gear = gear === "R" ? "P" : "R"; S.car.speed_mph = gear === "R" ? 2 : 0; break;
      case "sim.drive": manualGear = false; break;
      case "sim.key":
        S.io.acc = !S.io.acc;
        if (!S.io.acc) { countdown = 3; S.power = { state: "shutting_down", seconds_left: 3 }; }
        else S.power = { state: "on", seconds_left: null };
        break;
      case "sim.climate":  // preview-only: show the set-aside climate controls
        cl.enabled = !cl.enabled; if (!cl.enabled) cl.auto = false;
        break;
    }
    push();
  }

  // ---------------------------------------------- fake WebSocket for app.js
  let sock = null;
  function push() { if (sock && sock.onmessage) sock.onmessage({ data: JSON.stringify(S) }); }

  class PreviewSocket {
    constructor() { sock = this; this.readyState = 1; setTimeout(push, 0); }
    send(text) { handle(JSON.parse(text)); }
    close() {}
  }
  PreviewSocket.OPEN = 1;
  window.WebSocket = PreviewSocket;

  setInterval(() => { tick(0.1); push(); }, 100);

  // --------------------------------------------- pretend backup camera feed
  const cv = document.createElement("canvas");
  cv.width = 720; cv.height = 480;
  const g = cv.getContext("2d");
  setInterval(() => {
    const img = document.getElementById("camera-img");
    if (!img || !img.dataset.live) return;
    const w = 720, h = 480, k = t;
    g.fillStyle = "#7896b4"; g.fillRect(0, 0, w, h * 0.38);
    g.fillStyle = "#3c5f3c"; g.fillRect(0, h * 0.38, w, h * 0.07);
    g.fillStyle = "#464e56"; g.fillRect(0, h * 0.45, w, h);
    g.fillStyle = "#5f646c";
    for (let y = h * 0.45; y < h; y += 80) g.fillRect(w * 0.1, y + (k * 60) % 80, w * 0.8, 6);
    const cx = w / 2 + 40 * Math.sin(k / 3);
    g.fillStyle = "#961e1e"; g.beginPath(); g.roundRect(cx - 120, h * 0.3, 240, h * 0.2, 18); g.fill();
    img.src = cv.toDataURL("image/jpeg", 0.7);
  }, 100);
})();
