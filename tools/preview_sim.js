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
    io: { acc: true, reverse: false, lights: false, dash_dim: 100 },
    display: { brightness: 100, reason: "day" },   // same maths as hamish/display/brightness.py   // lights = headlights on (night theme)
    // Settings > Data (NAS). The preview can't reach a real NAS, so it only pretends.
    nas: { enabled: false, server: "", share: "", folder: "Hamish", username: "", has_password: false,
           waiting: 0, busy: false, message: "", last_upload: null },
    // Fuel page (same maths as hamish/fuel/service.py). Starts with a pretend
    // history so the preview has something to show while parked.
    fuel: { instant_mpg: 0, drive_mpg: null, drive_miles: 0, trip_mpg: 21.8, trip_miles: 142.3,
            average_mpg: 21.6, level_pct: 64, gallons_left: 12.3, range_miles: 245, reserve_miles: 20,
            chart: [19.4, 22.8, 24.1, 18.2, null, null, 21.7, 23.5, 25.2, 20.9, 17.6, 22.3], chart_now: null },
    camera: { active: false, reason: "" },
    carplay: { available: false, connected: false, visible: false, full: false, user_small: false },
    music: { library: LIB, index: 0, playing: false, position: 0, volume: 40,
             title: LIB[0].title, artist: LIB[0].artist, duration: LIB[0].duration, drive: "",
             // Inputs (same as hamish/music/sources.py), with pretend versions here
             source: "local", sources: [["local", "Music"], ["bluetooth", "Bluetooth"], ["aux", "AUX"], ["radio", "Radio"]],
             drives: [], message: "" },
    bluetooth: { device: "", pairing: false, seconds_left: 0, title: "", artist: "", playing: false, position: 0, duration: 0 },
    aux: { playing: false },
    // Hands-free calls (same shape as hamish/phone/service.py). The pretend
    // phone links when Bluetooth is paired; "Ring" on the sim bar calls in.
    phone: { connected: false, device: "", calls: [], muted: false, syncing: false, message: "",
             contacts: [{ name: "Auto Shop", numbers: ["312-555-0199"] }, { name: "Mom", numbers: ["+1 (312) 555-0142"] },
                        { name: "Sam Rivera", numbers: ["+13125550123", "3125550777"] }],
             recents: [{ name: "Mom", number: "+13125550142", kind: "missed", when: new Date(Date.now() - 3.6e6).toISOString() },
                       { name: "Auto Shop", number: "3125550199", kind: "dialed", when: new Date(Date.now() - 9e7).toISOString() }] },
    steering: { angle_deg: 0, seen: true },   // the pretend car's steering wheel (+ = left)
    radio: { freq: 101.1, presets: [93.1, 101.1, 104.3], playing: false, message: "", station: "", radiotext: "" },
    // Tire pressures (hamish/tpms.py): four pretend sensors already learned
    tpms: { enabled: true, learned: 4, low: [], low_psi: 30, lowest_psi: 35.2,
            tires: [{ id: "a", psi: 35.6 }, { id: "b", psi: 35.2 }, { id: "c", psi: 36.0 }, { id: "d", psi: 35.8 }] },
    // Steering-wheel buttons (hamish/wheel.py), learned on Settings > Wheel
    wheel: { learning: false, captured: null, buttons: [], message: "",
             actions: [["volume_up", "Volume +"], ["volume_down", "Volume −"], ["next", "Next song"],
                       ["prev", "Previous song"], ["play_pause", "Play / pause"], ["mute", "Mute"],
                       ["answer_hangup", "Answer / hang up"], ["source", "Change input"]] },
    power: { state: "on", seconds_left: null },
    ui: { view: "music", simulate: true, sim_drive: "manual" },   // starts parked
    update: { current: "v0.1.0", previous: null, available: null, source: null, status: "idle", message: "" },
  };

  // Equalizer presets (same numbers as hamish/settings/equalizer.py)
  const PRESETS = {
    "Flat": [0, 0, 0, 0, 0, 0, 0, 0, 0, 0], "Bass boost": [6, 5, 4, 2, 0, 0, 0, 0, 0, 0],
    "Road noise": [3, 3, 1, 0, -1, 0, 1, 2, 3, 2], "Vocal": [-2, -2, -1, 0, 2, 4, 4, 2, 0, -1],
    "Treble": [0, 0, 0, 0, 0, 0, 2, 4, 5, 6], "Loudness": [5, 4, 2, 0, -1, 0, 0, 2, 4, 4],
  };
  const LAYOUT_DEFAULTS = { look: "sleek", status_panel: "left", panel_width: "normal", bar_size: "normal", text_size: "auto",
                            app_order: ["carplay", "phone", "music", "camera", "car", "fuel", "system"],
                            panel_items: HAMISH_CATALOG.panel };
  // Which items the pretend car reports (like the Pi asking PID 0x00, 0x20...):
  // no oil temperature or odometer, so those show "not on this car"
  const NOT_ON_CAR = ["oil_f", "odometer_mi"];
  S.obd = { checked: true, unsupported: NOT_ON_CAR,
            supported: HAMISH_CATALOG.items.filter((i) => i.source === "car" && !NOT_ON_CAR.includes(i.key)).map((i) => i.key) };
  S.settings = { locked: false, message: "", presets: Object.keys(PRESETS),
                 bands: ["31", "63", "125", "250", "500", "1k", "2k", "4k", "8k", "16k"],
                 eq_preset: "Flat", eq_gains: PRESETS.Flat, theme: "daylight", night_theme: "midnight", volume_mode: "fixed", startup_volume: 40,
                 startup_style: "animated", startup_text: "HAMISH", startup_subtext: "the Highlander", startup_seconds: 3, custom_themes: [], ...structuredClone(LAYOUT_DEFAULTS),
                 catalog: HAMISH_CATALOG.items, car_tiles: [...HAMISH_CATALOG.tiles],
                 brightness_day: 100, brightness_night: 60, brightness_follow_dash: true,
                 camera_guides: { show: true, follow: true, flip: false, up: 0, width: 100, shift: 0 },
                 max_tiles: HAMISH_CATALOG.max_tiles, max_panel: HAMISH_CATALOG.max_panel };

  // ---------------------------------------------------- added with PR #3
  // Towing mode, live warnings, the trailer light check, Wi-Fi setup and GPS.
  // Pretend versions of hamish/fuel, hamish/alerts.py, hamish/trailer,
  // hamish/wifi (SimWifi) and hamish/gps (SimGps), same words as the real ones.
  S.settings.towing = false;
  S.fuel.towing = false;
  S.alerts = { active: [], history: [] };
  S.trailer = { fitted: true, link: true, car_data: true, brake: false, faults: [],
                plug: { tail: "off", left: "off", right: "off" }, car: { tail: "off", left: "off", right: "off" },
                checks: { tail: false, left: false, right: false, brake: false } };
  S.wifi = { available: true, state: "connected", connected: "Home", signal: null, networks: [],
             scanned: false, scanning: false, busy: false, message: "" };
  S.gps = { present: true, fix: false, sats: 0, lat: null, lon: null, clock_set_at: null, message: "" };
  let overheat = false;                     // simulator "Overheat": pretend the cooling has failed

  // ---- the trailer plug (same rules as hamish/sim/world.py + hamish/trailer/service.py)
  const trlWorld = { blinker: "none", hazard: false, pedal: false, fault: "", brake: false };
  const TRL_MISSING_S = 3, TRL_CLEAR_S = 1, TRL_HOLD_S = 1.5;
  const CHECK_WIRING = "Check the trailer fuse and the converter box in the back of Hamish.";
  const TRL_TEXT = {
    "tail": ["Trailer running lights not working",
             "Hamish's lights are on, but the trailer plug's running-light pin has no power. " + CHECK_WIRING],
    "left-turn": ["Trailer left signal not working",
                  "Hamish is signalling left, but the trailer plug's left pin isn't flashing. " + CHECK_WIRING],
    "right-turn": ["Trailer right signal not working",
                   "Hamish is signalling right, but the trailer plug's right pin isn't flashing. " + CHECK_WIRING],
    "left-brake": ["Trailer brake light not working (left)",
                   "The brake is on, but the trailer plug's left pin has no power. " + CHECK_WIRING],
    "right-brake": ["Trailer brake light not working (right)",
                    "The brake is on, but the trailer plug's right pin has no power. " + CHECK_WIRING],
  };
  let trlFaults = {}, trlBad = {}, trlGood = {}, trlSignalAt = {};
  // What reaches the plug: a side flashes for its signal or the hazards, is
  // steady for the brake, and the pretend broken wire never has power
  function plugNow() {
    const side = (name) => trlWorld.fault === name ? "off"
      : trlWorld.blinker === name || trlWorld.hazard ? "flashing" : trlWorld.brake ? "on" : "off";
    return { tail: S.io.lights ? "on" : "off", left: side("left"), right: side("right") };
  }
  function trailerReset() {   // "Start again", and every new drive
    S.trailer.checks = { tail: false, left: false, right: false, brake: false };
    trlFaults = {}; trlBad = {}; trlGood = {};
    S.trailer.faults = [];
  }
  function trailerStep() {
    const tr = S.trailer, now = t, plug = plugNow();
    // What the car is sending to each wire (the real unit hears this on CAN).
    // A side counts as signalling until 1.5 s after it was last reported.
    for (const side of ["left", "right"]) if (trlWorld.blinker === side || trlWorld.hazard) trlSignalAt[side] = now;
    const car = { tail: S.io.lights ? "on" : "off" };
    for (const side of ["left", "right"]) {
      const signalling = trlSignalAt[side] !== undefined && now - trlSignalAt[side] < TRL_HOLD_S;
      // signalling while braking: flashing or steady both count ("power")
      car[side] = signalling ? (trlWorld.brake ? "power" : "flashing") : trlWorld.brake ? "on" : "off";
    }
    // The light check: tick each light once it's seen at the plug
    if (plug.tail === "on") tr.checks.tail = true;
    for (const side of ["left", "right"]) {
      if (plug[side] === "flashing" && (car[side] === "flashing" || car[side] === "power")) tr.checks[side] = true;
    }
    if (plug.left === "on" && plug.right === "on") tr.checks.brake = true;
    // Faults: the car sends power for 3 s in a row and the plug has none.
    // They stay until that wire works again for 1 s (or Start again).
    const works = (sending, at) => sending === "flashing" ? at === "flashing" : at === "on" || at === "flashing";
    const live = new Set();
    for (const c of ["tail", "left", "right"]) {
      const sending = car[c];
      if (!["on", "flashing", "power"].includes(sending)) continue;
      const id = c === "tail" ? "tail" : `${c}-${sending === "on" ? "brake" : "turn"}`;
      live.add(id);
      if (works(sending, plug[c])) {
        delete trlBad[id]; trlGood[id] ??= now;
        if (trlFaults[id] && now - trlGood[id] >= TRL_CLEAR_S) delete trlFaults[id];
      } else {
        delete trlGood[id]; trlBad[id] ??= now;
        if (!trlFaults[id] && now - trlBad[id] >= TRL_MISSING_S) {
          let [title, detail] = TRL_TEXT[id];
          const other = c === "left" ? "right" : "left";
          if (id.endsWith("-turn") && plug[other] === "flashing" && !["flashing", "power"].includes(car[other])) {
            title = "Trailer left and right look swapped";
            detail = `Hamish is signalling ${c}, but the plug's ${other} pin is flashing instead. `
                   + "Check how the converter box (or the sense cable) is wired.";
          }
          trlFaults[id] = { id, title, detail };
        }
      }
    }
    for (const pending of [trlBad, trlGood]) for (const id of Object.keys(pending)) if (!live.has(id)) delete pending[id];
    Object.assign(tr, { plug, car, brake: plug.left === "on" && plug.right === "on", faults: Object.values(trlFaults) });
  }

  // ---- live warnings (same rules and words as hamish/alerts.py, engine heat + trailer)
  const alertPending = {};
  let alertT = 0;
  function alertsStep() {
    const A = S.alerts, now = Date.now() / 1000, c = S.car;
    const up = new Set(A.active.map((a) => a.id));
    const problems = {};   // id -> [level, title, detail, seconds it must last first]
    // trailer lights: only while Towing mode is on
    if (S.settings.towing) for (const f of S.trailer.faults) problems[`trailer-${f.id}`] = ["warn", f.title, f.detail, 0];
    // low tire (tire sensors, hamish/tpms.py), from "Flat tire" on the sim bar
    if (S.tpms.low.length) problems["tire-low"] = ["warn", "Low tire pressure",
      `${Math.min(...S.tpms.low).toFixed(0)} psi (should be at least ${S.tpms.low_psi}). Check the tires when it's safe to stop.`, 5];
    if (c.online) {
      const cool = c.coolant_f;
      if (cool >= 240 || (up.has("overheat") && cool >= 235)) {
        problems.overheat = ["danger", "Engine overheating", `${cool.toFixed(0)}°F. Pull over when it's safe, turn the engine off `
                             + "and let it cool. Don't open the radiator cap while it's hot.", 3];
      } else if (cool > 230 || (up.has("hot") && cool > 225)) {
        problems.hot = ["warn", "Engine running hot", `${cool.toFixed(0)}°F (normal is under 230°F)`, up.has("overheat") ? 0 : 5];
      }
    } else {
      // no car data: keep the car warnings that are up as they are
      for (const a of A.active) if (!a.id.startsWith("trailer-") && a.id !== "tire-low") problems[a.id] = [a.level, a.title, a.detail, 0];
    }
    for (const [id, [level, title, detail, delay]] of Object.entries(problems)) {
      alertPending[id] ??= now;
      const a = A.active.find((x) => x.id === id);
      if (a) Object.assign(a, { level, detail });
      else if (now - alertPending[id] >= delay) A.active.push({ id, level, title, detail, since: now, acked: false });
    }
    for (const id of Object.keys(alertPending)) if (!(id in problems)) delete alertPending[id];
    for (const a of A.active.filter((x) => !(x.id in problems))) {
      A.active = A.active.filter((x) => x !== a);
      A.history = [{ id: a.id, level: a.level, title: a.title, detail: a.detail, since: a.since, until: now }, ...A.history].slice(0, 20);
    }
  }

  // ---- pretend Wi-Fi (same networks and words as SimWifi + WifiService)
  const WIFI_NEARBY = { "Home": [78, true], "Phone hotspot": [64, true], "Neighbours 5G": [52, true], "Coffee Shop Guest": [35, false] };
  const wifiKnown = new Set(["Home"]);
  let wifiScan = [];
  function wifiPublish() {
    const w = S.wifi;
    const nets = wifiScan.map((n) => ({ ...n, saved: wifiKnown.has(n.ssid), active: n.ssid === w.connected }));
    for (const ssid of [...wifiKnown].sort()) {   // saved but not seen in the last scan
      if (!wifiScan.some((n) => n.ssid === ssid)) nets.push({ ssid, signal: null, secure: true, saved: true, active: ssid === w.connected });
    }
    nets.sort((a, b) => (b.active - a.active) || ((a.signal === null) - (b.signal === null)) || ((b.signal || 0) - (a.signal || 0)));
    w.networks = nets;
    w.signal = (nets.find((n) => n.active) || {}).signal ?? null;
  }
  wifiPublish();

  // ---- pretend GPS: finds satellites a few seconds after start, then moves east at the car's speed
  let gpsT = 0;
  function gpsStep(dt) {
    const g = S.gps;
    gpsT += dt;
    if (gpsT < 4) { g.sats = Math.floor(gpsT * 1.5); return; }   // still looking
    if (!g.fix) Object.assign(g, { fix: true, sats: 9, lat: 39.8283, lon: -98.5795 });   // Lebanon, Kansas
    g.lon += (S.car.speed_mph * dt / 3600) / (69.17 * Math.cos(g.lat * Math.PI / 180));
  }

  // The preview starts parked; "Resume drive loop" starts the pretend drive
  let style = "loop", styleT = 0;   // driving style from the simulator bar
  let t = 0, manualGear = true, gear = "P", linger = 0, countdown = 0;
  const later = (ms, fn) => setTimeout(() => { fn(); push(); }, ms);

  S.startup = { has_image: false, version: 0, message: "" };
  // A stand-in startup picture for the preview: a plain silver oval badge
  // with an "H" (the real one is whatever picture the driver loads)
  function sampleStartupImage() {
    const c = document.createElement("canvas"); c.width = 600; c.height = 360;
    const g = c.getContext("2d");
    const grad = g.createLinearGradient(0, 40, 0, 320);
    grad.addColorStop(0, "#f4f5f7"); grad.addColorStop(0.5, "#8d939c"); grad.addColorStop(1, "#d9dce1");
    g.strokeStyle = grad; g.lineWidth = 22;
    g.beginPath(); g.ellipse(300, 180, 260, 150, 0, 0, Math.PI * 2); g.stroke();
    g.fillStyle = grad; g.font = "200 210px system-ui, sans-serif"; g.textAlign = "center"; g.textBaseline = "middle";
    g.fillText("H", 300, 190);
    return c.toDataURL("image/png");
  }

  // --------------------------------------------------------------- the car
  function tick(dt) {
    t += dt;
    const c = S.car, cl = S.climate;
    // How the pretend car drives (same as hamish/sim/world.py):
    //   loop = 4-minute demo (park, reverse out of the driveway, town driving)
    //   slow / moderate / fast = city / suburban / highway, stop = brake to Park
    const before = c.speed_mph;
    styleT += dt;
    if (!manualGear && S.io.acc) {
      if (style === "loop") {
        const k = t % 240;
        if (k < 15) { gear = "P"; c.speed_mph = 0; }
        else if (k < 25) { gear = "R"; c.speed_mph = 3; }
        else if (k < 30) { gear = "P"; c.speed_mph = 0; }
        else { gear = "D"; c.speed_mph = Math.max(0, 22 + 24 * Math.sin((k - 30) / 18) - 3); }
      } else {
        // speed up about 5 mph/s, brake about 8 mph/s: no jumping from 0 to 70
        const target = targetSpeed();
        c.speed_mph = Math.max(0, c.speed_mph + Math.max(-8 * dt, Math.min(5 * dt, target - c.speed_mph)));
        if (style === "stop" && c.speed_mph === 0) gear = "P";
        else if (c.speed_mph > 0 || target > 0) gear = "D";
      }
    }
    if (!S.io.acc) { gear = "P"; c.speed_mph = 0; }
    c.online = S.io.acc;
    // engine speed: the gearbox shifts up above 20 mph so rpm climbs more slowly
    c.rpm = !S.io.acc ? 0 : gear === "D"
      ? Math.round(c.speed_mph < 20 ? 700 + c.speed_mph * 38 : 1100 + c.speed_mph * 18)
      : Math.round(700 + c.speed_mph * 60);
    // coolant warms toward 195 F, or creeps up to 250 F with the pretend cooling fault
    c.coolant_f += (overheat ? (250 - c.coolant_f) * 0.04 : (195 - c.coolant_f) * 0.005) * dt;
    // accelerator: enough to hold speed, more to speed up, none while slowing
    const accel = (c.speed_mph - before) / dt;
    c.throttle_pct = (c.speed_mph <= 0 && accel <= 0) || accel < -0.5 ? 0
      : Math.round(Math.max(0, Math.min(100, c.speed_mph * 0.8 + (c.speed_mph ? 8 : 0) + accel * 9)));
    c.load_pct = Math.round(Math.min(100, c.throttle_pct * 1.2 + 15));
    // Extra readings (rough but believable, like hamish/sim/ecu.py)
    c.trans_f = (c.trans_f ?? 75) + ((S.io.acc ? 165 + c.throttle_pct * 0.4 + (S.settings.towing ? 25 : 0) : 88)
                                    - (c.trans_f ?? 75)) * 0.002 * dt;   // hotter pulling a trailer
    c.stft_pct = 1.6; c.ltft_pct = -2.3;
    c.map_psi = +((30 + c.throttle_pct * 0.7) * 0.145).toFixed(1);
    c.timing_deg = +(12 + c.speed_mph / 10).toFixed(1);
    c.run_min = Math.round(t / 60);
    c.mil_miles = S.codes.stored.length ? 26 : 0; c.cleared_miles = 820;
    c.baro_inhg = 29.24; c.lambda = 1.0; c.pedal_pct = c.throttle_pct;
    c.cat_f = Math.round(c.coolant_f * 3.6);
    c.maf_gps = S.io.acc ? +(2.5 + 0.45 * c.throttle_pct).toFixed(1) : 0;
    c.fuel_gph = +(c.maf_gps / 14.7 / 745 * 3600 * 0.264).toFixed(2);
    fuelStep(dt);
    // brake lights: the simulator's Brake button, slowing down, or holding still in Drive
    trlWorld.brake = S.io.acc && (trlWorld.pedal || accel < -1 || (c.speed_mph === 0 && gear === "D"));
    trailerStep();
    carplayStep();
    // Pretend "car's own messages" (hamish/canbus on the real car), so the
    // Sleek look's car picture shows the gear, lights, turn signals and doors
    S.bus = S.io.acc ? { seen: true, gear, speed_mph: c.speed_mph, rpm: c.rpm, doors_open: [...openDoors],
                         low_beam: !!S.io.lights, tail_lights: !!S.io.lights, blinker: trlWorld.blinker,
                         hazard: trlWorld.hazard, brake: trlWorld.brake } : { seen: false };
    gpsStep(dt);
    alertT += dt;
    if (alertT >= 1) { alertT = 0; if (S.power.state === "on") alertsStep(); }   // warnings look once a second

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
    // pretend phone: pairs 3 s after "Pair a phone", then plays made-up songs
    const bt = S.bluetooth;
    if (bt.pairing) {
      btPairT += dt; bt.seconds_left = Math.max(0, Math.round(120 - btPairT));
      if (btPairT >= 3) { Object.assign(bt, { pairing: false, seconds_left: 0, device: "Trae's iPhone (pretend)" });
                          btSong(0); bt.playing = m.source === "bluetooth"; }
    }
    if (bt.playing) { bt.position += dt; if (bt.position >= bt.duration) btSong(btIndex + 1); }
    phoneStep(dt);

    // settings lock while moving
    S.settings.locked = c.online && c.speed_mph > 0;
    // screen brightness: Day, Night, or Night scaled by the dash dimmer (20 % floor)
    { const st = S.settings, io = S.io;
      if (!io.lights) S.display = { brightness: st.brightness_day, reason: "day" };
      else if (st.brightness_follow_dash) S.display = { brightness: Math.max(5, Math.round(
        st.brightness_night * (0.2 + 0.8 * io.dash_dim / 100))), reason: "dash" };
      else S.display = { brightness: st.brightness_night, reason: "night" }; }

    // drive report: keep lowest/highest readings while the engine runs
    if (S.power.state === "on" && c.online) {
      if (c.speed_mph > 0) seen.moving += dt;
      if (c.rpm > 400) for (const k of ["coolant_f", "battery_v", "intake_f", "rpm", "load_pct"]) {
        const v = c[k]; seen[k] = seen[k] ? [Math.min(seen[k][0], v), Math.max(seen[k][1], v)] : [v, v];
      }
    }

    // key-off countdown
    if (S.power.state === "shutting_down" || S.power.state === "holding") {
      countdown -= dt;
      S.power.seconds_left = Math.max(0, Math.round(countdown));
      if (countdown <= 0) S.power = { state: "off", seconds_left: 0 };
    }
  }

  // ---------------------------------------------------------------- fuel
  const TANK = 19.2, fuelSums = { dm: 0, dg: 0, tm: 142.3, tg: 142.3 / 21.8, am: 100, ag: 100 / 21.6,
                                tam: 50, tag: 50 / 15, min: [0, 0, 0] };   // tam/tag = towing average
  const mpg = (m, g) => (g > 0.001 && m > 0.05 ? Math.round((m / g) * 10) / 10 : null);
  // Same rules as hamish/app.py (_carplay_wanted / _carplay_full_wanted):
  // CarPlay shows when picked (not over the camera, a call or a red card), and
  // fills the screen while a phone is connected, unless a warning hasn't been
  // seen yet or the driver tapped "exit full screen".
  function carplayStep() {
    const cp = S.carplay, alerts = S.alerts.active || [];
    cp.visible = S.ui.view === "carplay" && !(S.camera && S.camera.active) && S.power.state === "on"
                 && !S.phone.calls.length && !alerts.some((a) => a.level === "danger" && !a.acked);
    cp.full = cp.visible && cp.connected && !cp.user_small && !alerts.some((a) => !a.acked);
  }

  function fuelStep(dt) {
    const c = S.car, f = S.fuel, z = fuelSums;
    if (!c.online) return;
    const maf = 2.5 + 0.45 * c.throttle_pct;                 // pretend air flow, g/s
    const gph = (maf * 3600) / (14.7 * 2748) * (S.settings.towing ? 1.4 : 1);   // a trailer burns more
    const miles = (c.speed_mph * dt) / 3600, gal = (gph * dt) / 3600;
    c.fuel_pct = Math.max(0, c.fuel_pct - (gal / TANK) * 100);
    z.dm += miles; z.dg += gal; z.tm += miles; z.tg += gal;
    const keep = Math.exp(-miles / 100);
    if (S.settings.towing) { z.tam = z.tam * keep + miles; z.tag = z.tag * keep + gal; }   // towing miles
    else { z.am = z.am * keep + miles; z.ag = z.ag * keep + gal; }
    z.min[0] += miles; z.min[1] += gal; z.min[2] += dt;
    // chart: one bar per 10 minutes of driving, last 12 bars (2 hours)
    if (z.min[2] >= 600) { f.chart = [...f.chart, mpg(z.min[0], z.min[1])].slice(-12); z.min = [0, 0, 0]; }
    f.chart_now = mpg(z.min[0], z.min[1]);
    const avg = S.settings.towing ? z.tam / z.tag : z.am / z.ag;   // the range uses the towing average
    Object.assign(f, {
      instant_mpg: c.speed_mph >= 1 ? Math.round(Math.min(99, c.speed_mph / gph) * 10) / 10 : 0,
      drive_mpg: mpg(z.dm, z.dg), drive_miles: Math.round(z.dm * 10) / 10,
      trip_mpg: mpg(z.tm, z.tg), trip_miles: Math.round(z.tm * 10) / 10,
      average_mpg: Math.round(avg * 10) / 10, level_pct: c.fuel_pct, towing: !!S.settings.towing,
      gallons_left: Math.round((c.fuel_pct / 100) * TANK * 10) / 10,
      range_miles: Math.max(0, Math.floor((c.fuel_pct / 100) * TANK * avg - 20)),   // hidden 20 mi reserve
    });
  }

  // ------------------------------------------------------- drive report
  // Same checks and limits as hamish/report.py
  const seen = { moving: 0 };
  const CHECKS = [["coolant_f", "Engine temperature", "°F", null, 230], ["battery_v", "Charging voltage", "V", 12.8, 15],
                  ["intake_f", "Intake air", "°F", null, 150], ["rpm", "Engine speed", "rpm", null, 6200],
                  ["load_pct", "Engine load", "%", null, 100]];
  function buildReport() {
    const f = S.fuel;
    const checks = CHECKS.map(([k, name, unit, low, high]) => {
      if (!seen[k]) return { name, ok: true, detail: "no reading this drive", missing: true };
      const d = unit === "V" ? 1 : 0, [lo, hi] = seen[k], fx = (v) => v.toFixed(d);
      const bad = [];
      if (low !== null && lo < low) bad.push(`went down to ${fx(lo)} ${unit} (low)`);
      if (high !== null && hi > high) bad.push(`went up to ${fx(hi)} ${unit} (high)`);
      return { name, ok: !bad.length, detail: bad.join("; ") || (fx(lo) === fx(hi) ? `${fx(hi)} ${unit}` : `${fx(lo)}–${fx(hi)} ${unit}`) };
    });
    checks.push({ name: "Car data (OBD)", ok: true, detail: "connected all drive" });
    checks.push({ name: "Fuel", ok: f.range_miles > 30,
                  detail: f.range_miles > 0 ? `${f.range_miles} mi range` : "0 mi range: fill up now" });
    const codes = [...S.codes.stored.map((c) => ({ ...c, kind: "stored", new: false })),
                   ...S.codes.pending.map((c) => ({ ...c, kind: "pending", new: false }))];
    S.report = { ready: true, distance_miles: f.drive_miles, moving_minutes: Math.round(seen.moving / 60),
                 average_mpg: f.drive_mpg, fuel_used_gallons: Math.round(fuelSums.dg * 100) / 100,
                 range_miles: f.range_miles, checks, codes, all_ok: checks.every((c) => c.ok) && !codes.length };
  }

  function targetSpeed() {
    const k = styleT;
    if (style === "slow") return k % 90 > 78 ? 0 : 22 + 7 * Math.sin(k / 9);       // red light every 1.5 min
    if (style === "moderate") return k % 120 > 105 ? 25 : 42 + 7 * Math.sin(k / 14);
    if (style === "fast") return 68 + 4 * Math.sin(k / 25);
    return 0;  // stop
  }

  function autoStep() {
    const cl = S.climate, err = cl.setpoint_f - cl.cabin_f, size = Math.abs(err);
    const target = Math.max(40, Math.min(140, cl.setpoint_f + 3 * err));
    cl.blend = Math.round(Math.max(0, Math.min(100, cl.blend + 0.06 * (target - cl.vent_f))));
    cl.fan = size < 1.5 ? 2 : size < 4 ? 3 : size < 8 ? 5 : 7;
    if (cl.mode !== "defrost") cl.mode = target > cl.cabin_f + 10 ? "feet" : target < cl.cabin_f - 5 ? "face" : "bilevel";
    cl.ac = target < cl.cabin_f - 2;
  }

  // ---- pretend phone calls (same steps as SimPhone in hamish/phone/service.py)
  let callId = 0, musicBeforeCall = false;
  function phoneName(number) {
    const tail = String(number).replace(/[^0-9]/g, "").slice(-10);
    const hit = S.phone.contacts.find((c) => c.numbers.some((n) => n.replace(/[^0-9]/g, "").slice(-10) === tail));
    return hit ? hit.name : "";
  }
  function phoneStep(dt) {
    const p = S.phone;
    p.connected = !!S.bluetooth.device;
    p.device = S.bluetooth.device;
    for (const c of p.calls) {
      c.age = (c.age || 0) + dt;
      // Outgoing: dialing -> ringing after 1 s -> answered 2 s later
      if (c.state === "dialing" && c.age > 1) c.state = "alerting";
      if (c.state === "alerting" && c.age > 3) { c.state = "active"; c.since = Date.now() / 1000; }
      // Nobody answers an incoming call for 25 s: it becomes a missed call
      if (c.state === "incoming" && c.age > 25) endCall(c);
    }
  }
  function startCall(number, state, outgoing) {
    const p = S.phone;
    // Pause songs from the Pi while on the phone (Bluetooth music pauses itself)
    if (!p.calls.length) { musicBeforeCall = S.music.playing; S.music.playing = false; }
    p.calls.push({ id: `/ag0/call${callId++}`, number, name: phoneName(number), state, since: null, outgoing, age: 0 });
  }
  function endCall(c) {
    const p = S.phone;
    p.calls = p.calls.filter((x) => x !== c);
    const kind = c.outgoing ? "dialed" : c.since ? "received" : "missed";
    p.recents.unshift({ name: c.name || c.number, number: c.number, kind, when: new Date().toISOString() });
    if (!p.calls.length) { p.muted = false; if (musicBeforeCall) S.music.playing = true; }
  }

  function play(i) {
    const m = S.music, lib = m.library, n = lib.length;
    if (m.source !== "local") setSource("local");   // tapping a song goes back to local music
    m.index = ((i % n) + n) % n;
    Object.assign(m, { playing: true, position: 0, title: lib[m.index].title, artist: lib[m.index].artist,
                       duration: lib[m.index].duration, drive: lib[m.index].drive || "" });
  }

  // ---- music inputs (pretend versions of Bluetooth, AUX and FM radio)
  let btPairT = 0, btIndex = 0;
  const BT_SONGS = [["Podcast: Road Trip Stories", "Episode 12", 1800], ["Blue Highway", "The Signals", 213],
                    ["Paired Up", "Wireless", 187]];
  function btSong(i) {
    btIndex = ((i % 3) + 3) % 3;
    const [title, artist, duration] = BT_SONGS[btIndex];
    Object.assign(S.bluetooth, { title, artist, duration, position: 0 });
  }
  // Switch input: the old one goes quiet, the new one starts (local waits for Play)
  function setSource(name) {
    const m = S.music;
    if (name === m.source) return;
    if (m.source === "local") m.playing = false;
    else S[m.source].playing = false;
    m.source = name;
    if (name === "bluetooth") S.bluetooth.playing = !!S.bluetooth.device;
    if (name === "aux" || name === "radio") S[name].playing = true;
  }
  // FM: odd tenths from 87.9 to 107.9 (US stations)
  function clampFreq(f) {
    let tenths = Math.round(Math.min(107.9, Math.max(87.9, f)) * 10);
    if (tenths % 2 === 0) tenths += 1;
    return Math.min(1079, tenths) / 10;
  }
  // Pretend USB stick: plugging it in adds its songs at the top of the list
  const USB_SONGS = [["Back Roads", "Hamish Mixtape", 201], ["Tailgate", "Hamish Mixtape", 176],
                     ["Low Gear", "Fuel Stop", 244], ["Highlander", "Fuel Stop", 229]]
    .map(([title, artist, duration]) => ({ title, artist, duration, album: "USB", drive: "HAMISH_USB" }));

  // ------------------------------------------------------- screen commands
  function handle(cmd) {
    const cl = S.climate, m = S.music;
    switch (cmd.cmd) {
      case "view.set":
        if (cmd.view === "climate" && !cl.enabled) break;   // climate is set aside: no dial screen
        S.ui.view = cmd.view;
        if (cmd.view === "camera") S.camera = { active: true, reason: "manual" };
        else if (S.camera.reason === "manual") S.camera = { active: false, reason: "" };
        break;
      case "music.play": cmd.index === undefined ? (m.playing = true) : play(cmd.index); break;
      // Play/pause/skip go to whichever input is on
      case "music.toggle":
        if (m.source === "local") m.playing = !m.playing;
        else if (m.source !== "bluetooth" || S.bluetooth.device) S[m.source].playing = !S[m.source].playing;
        break;
      case "music.next": case "music.prev": {
        const dir = cmd.cmd === "music.next" ? 1 : -1;
        if (m.source === "local") dir < 0 && m.position > 3 ? (m.position = 0) : play(m.index + dir);
        else if (m.source === "bluetooth" && S.bluetooth.device) btSong(btIndex + dir);
        else if (m.source === "radio" && S.radio.presets.length) {   // next / previous preset
          const p = S.radio.presets, f = S.radio.freq;
          const nxt = dir > 0 ? (p.find((x) => x > f) ?? p[0]) : ([...p].reverse().find((x) => x < f) ?? p[p.length - 1]);
          S.radio.freq = nxt;
        }
        break;
      }
      case "music.source": setSource(cmd.name); break;
      case "sim.steer": {   // turn the pretend steering wheel 90 degrees, up to 1.5 turns
        const step = { left: 90, right: -90 }[cmd.dir] || 0;
        S.steering.angle_deg = Math.max(-540, Math.min(540, S.steering.angle_deg + step));
        break;
      }
      case "sim.call":   // pretend incoming call from Mom (pairs the pretend phone first)
        if (!S.bluetooth.device) S.bluetooth.device = "Trae's iPhone (pretend)";
        S.phone.connected = true;
        startCall("+13125550142", S.phone.calls.length ? "waiting" : "incoming", false);
        break;
      case "phone.dial": {
        const n = String(cmd.number).replace(/[^0-9+*#]/g, "");
        if (!S.phone.connected) S.phone.message = "No phone connected";
        else if (n) { S.phone.message = ""; startCall(n, "dialing", true); }
        break;
      }
      case "phone.answer": {
        const ring = S.phone.calls.find((c) => c.state === "incoming" || c.state === "waiting");
        if (ring) {
          for (const c of S.phone.calls) if (c.state === "active") c.state = "held";   // second call: hold the first
          ring.state = "active"; ring.since = Date.now() / 1000;
        }
        break;
      }
      case "phone.hangup": {
        const calls = S.phone.calls;
        const c = calls.find((x) => ["active", "dialing", "alerting"].includes(x.state))
               || calls.find((x) => ["incoming", "waiting", "held"].includes(x.state));
        if (c) endCall(c);
        const held = S.phone.calls.find((x) => x.state === "held");
        if (held && !S.phone.calls.some((x) => x.state === "active")) held.state = "active";
        break;
      }
      case "phone.mute": if (S.phone.calls.length) S.phone.muted = !S.phone.muted; break;
      case "phone.key": break;     // tones only matter on a real call
      case "phone.sync": S.phone.message = "Contacts are up to date (pretend phone)"; break;
      case "bt.pair": btPairT = 0; Object.assign(S.bluetooth, { pairing: true, seconds_left: 120 }); break;
      case "radio.step": {
        let f = S.radio.freq + 0.2 * (cmd.dir > 0 ? 1 : -1);
        if (f > 107.91) f = 87.9; else if (f < 87.89) f = 107.9;
        S.radio.freq = clampFreq(f); break;
      }
      case "radio.tune": S.radio.freq = clampFreq(cmd.freq); break;
      case "radio.preset": {
        const r = S.radio;
        if (r.presets.includes(r.freq)) r.presets = r.presets.filter((f) => f !== r.freq);
        else if (r.presets.length >= 6) r.message = "Up to 6 presets: remove one first";
        else r.presets = [...r.presets, r.freq].sort((a, b) => a - b);
        break;
      }
      case "sim.usb": {
        const plugged = m.library.some((t) => t.drive);
        const current = m.library[m.index];
        m.library = plugged ? LIB : [...USB_SONGS, ...LIB];
        m.drives = plugged ? [] : ["HAMISH_USB"];
        m.message = plugged ? "USB drive removed" : "USB drive HAMISH_USB: 4 songs";
        const still = m.library.indexOf(current);
        if (still < 0) { m.playing = false; play(0); m.playing = false; } else m.index = still;
        if (!plugged) { setSource("local"); if (!["carplay", "camera"].includes(S.ui.view)) S.ui.view = "music"; }
        break;
      }
      case "music.volume": m.volume = Math.max(0, Math.min(100, cmd.value)); break;
      case "nas.save": {
        if (S.settings.locked) { S.nas.message = "Settings are locked while driving"; break; }
        const v = cmd.values, n = S.nas;
        for (const k of ["server", "share", "folder", "username"]) if (k in v) n[k] = v[k].trim();
        if (v.password) n.has_password = true;
        if ("enabled" in v) n.enabled = v.enabled;
        if (n.enabled && !(n.server && n.share)) { n.enabled = false; n.message = "Fill in the server and share first"; break; }
        n.message = "Saved";
        break;
      }
      case "nas.test": case "nas.upload":
        S.nas.busy = true;
        later(900, () => Object.assign(S.nas, { busy: false,
          message: "Preview only: in the car this connects to your NAS and sends the drive files." }));
        break;
      case "fuel.reset_trip": fuelSums.tm = 0; fuelSums.tg = 0; S.fuel.trip_miles = 0; S.fuel.trip_mpg = null; break;
      case "codes.read":
        S.codes.busy = true; later(800, () => Object.assign(S.codes, { busy: false, message: "Checked just now" }));
        break;
      case "codes.clear":
        Object.assign(S.codes, { stored: [], pending: [], mil: false, message: "Codes cleared" });
        break;
      case "climate.set":
        if (!cl.enabled) break;
        cl[cmd.name] = cmd.name === "fan" ? Math.max(0, Math.min(7, cmd.value))
                     : cmd.name === "blend" ? Math.max(0, Math.min(100, cmd.value)) : cmd.value;
        break;
      case "climate.auto": if (cl.enabled) cl.auto = cmd.on; break;
      case "climate.setpoint": if (cl.enabled) cl.setpoint_f = Math.max(60, Math.min(85, cmd.value)); break;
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
        // brightness works while driving; everything else waits until parked
        if (st.locked && !cmd.key.startsWith("brightness_")) { st.message = "Settings are locked while driving"; break; }
        st.message = "";
        if (cmd.key === "eq_preset") { st.eq_preset = cmd.value; st.eq_gains = [...PRESETS[cmd.value]]; }
        else if (cmd.key === "eq_gains") {
          st.eq_gains = cmd.value.map((g) => Math.max(-12, Math.min(12, g)));
          const match = Object.keys(PRESETS).find((p) => PRESETS[p].join() === st.eq_gains.join());
          st.eq_preset = match || "Custom";
        } else if ((cmd.key === "car_tiles" || cmd.key === "panel_items")
                   && cmd.value.filter((k) => HAMISH_CATALOG.items.some((i) => i.key === k)).length
                      > (cmd.key === "car_tiles" ? st.max_tiles : st.max_panel)) {
          st.message = `up to ${cmd.key === "car_tiles" ? st.max_tiles : st.max_panel} items`;
        } else st[cmd.key] = cmd.value;
        break;
      }
      case "settings.save_theme": {   // same rules as SettingsService.save_theme
        const st = S.settings;
        if (st.locked) { st.message = "Settings are locked while driving"; break; }
        const old = st.custom_themes.find((x) => x.id === cmd.id);
        const slotKey = cmd.slot === "night" ? "night_theme" : "theme";   // Day or Night slot
        if (old) { old.colors = { ...cmd.colors }; st[slotKey] = old.id; break; }
        let n = 1; while (st.custom_themes.some((x) => x.id === `custom-${n}`)) n++;
        if (n > 8) { st.message = "up to 8 custom themes"; break; }
        st.custom_themes = [...st.custom_themes, { id: `custom-${n}`, name: `Custom ${n}`, colors: { ...cmd.colors } }];
        st[slotKey] = `custom-${n}`;
        break;
      }
      case "settings.delete_theme": {
        const st = S.settings;
        if (st.locked) { st.message = "Settings are locked while driving"; break; }
        st.custom_themes = st.custom_themes.filter((x) => x.id !== cmd.id);
        if (st.theme === cmd.id) st.theme = "daylight";
        if (st.night_theme === cmd.id) st.night_theme = "midnight";
        break;
      }
      case "settings.reset_layout":
        if (!S.settings.locked) Object.assign(S.settings, structuredClone(LAYOUT_DEFAULTS));
        break;
      case "startup.load_image":
        // The preview has no USB port: pretend a startup.png was found, and use
        // a simple drawn badge as the picture
        if (S.settings.locked) { S.settings.message = "Settings are locked while driving"; break; }
        S.startup = { has_image: true, version: 1, message: "Loaded startup.png (pretend USB stick)", url: sampleStartupImage() };
        break;
      case "sim.dimmer":   // roll the pretend dash dimmer wheel down a step
        S.io.dash_dim = S.io.dash_dim <= 10 ? 100 : S.io.dash_dim - 30;
        break;
      case "sim.signal": {   // turn-signal stalk: left / right, the same again cancels
        const side = cmd.dir;
        trlWorld.blinker = side === trlWorld.blinker || !["left", "right"].includes(side) ? "none" : side;
        S.ui.sim_signal = trlWorld.blinker;
        break;
      }
      case "sim.hazard": trlWorld.hazard = !trlWorld.hazard; S.ui.sim_hazard = trlWorld.hazard; break;
      case "sim.brake": trlWorld.pedal = !trlWorld.pedal; S.ui.sim_brake = trlWorld.pedal; break;
      case "sim.trailer_fault":   // pretend the trailer plug's left wire has died
        trlWorld.fault = trlWorld.fault ? "" : "left"; S.ui.sim_trailer_fault = !!trlWorld.fault; break;
      case "trailer.check_reset": trailerReset(); break;
      case "sim.overheat": overheat = !overheat; S.ui.sim_overheat = overheat; break;
      case "alerts.ack": {   // the X on a banner, or OK on the red card
        const a = S.alerts.active.find((x) => x.id === cmd.id);
        if (a) a.acked = true;
        break;
      }
      case "wifi.scan": {
        const w = S.wifi;
        if (w.scanning) break;
        Object.assign(w, { scanning: true, message: "" });
        later(1000, () => {
          wifiScan = Object.entries(WIFI_NEARBY).map(([ssid, [signal, secure]]) => ({ ssid, signal, secure }));
          Object.assign(w, { scanning: false, scanned: true });
          wifiPublish();
          w.message = `Found ${wifiScan.length} networks.`;
        });
        break;
      }
      case "wifi.connect": {   // any password of 8+ characters works, except "wrongpassword"
        const w = S.wifi, ssid = String(cmd.ssid || ""), pw = String(cmd.password || "");
        if (S.settings.locked) { w.message = "Wi-Fi changes are locked while driving"; break; }
        if (pw && (pw.length < 8 || pw.length > 63)) { w.message = "Wi-Fi passwords are 8 to 63 characters long."; break; }
        Object.assign(w, { busy: true, message: `Joining ${ssid}...` });
        later(1000, () => {
          const near = WIFI_NEARBY[ssid];
          let message;
          if (!near) message = "Can't see that network any more. Move closer and scan again.";
          else if (near[1] && !(wifiKnown.has(ssid) && !pw) && (!pw || pw === "wrongpassword")) {
            message = "Wrong password, or the network turned it down. Check it and try again.";
          } else {
            wifiKnown.add(ssid);
            Object.assign(w, { connected: ssid, state: "connected" });
            message = `Connected to ${ssid}.`;
          }
          w.busy = false;
          wifiPublish();
          w.message = message;
        });
        break;
      }
      case "wifi.forget": {
        const w = S.wifi, ssid = String(cmd.ssid || "");
        if (S.settings.locked) { w.message = "Wi-Fi changes are locked while driving"; break; }
        if (!wifiKnown.has(ssid)) { w.message = `${ssid} isn't saved.`; break; }
        wifiKnown.delete(ssid);
        if (w.connected === ssid) Object.assign(w, { connected: null, state: "disconnected" });
        wifiPublish();
        w.message = `Forgot ${ssid}.`;
        break;
      }
      case "sim.carplay":   // pretend an iPhone's CarPlay connected / disconnected
        S.carplay.connected = !S.carplay.connected;
        S.carplay.user_small = false;   // a fresh connection starts full screen
        if (S.carplay.connected) S.ui.view = "carplay";
        carplayStep();
        break;
      case "carplay.full":   // the exit / full screen button
        S.carplay.user_small = !cmd.on;
        carplayStep();
        break;
      case "sim.door": {   // open/close the pretend driver's door (then the back door too)
        const order = [["fl"], ["fl", "rl"], []];
        const now = order.findIndex((o) => o.join() === openDoors.join());
        openDoors = order[(now + 1) % order.length];
        break;
      }
      case "sim.lights":   // pretend the headlights were switched on/off
        S.io.lights = !S.io.lights;
        break;
      case "sim.reverse":
        manualGear = true; S.ui.sim_drive = "manual"; gear = gear === "R" ? "P" : "R"; S.car.speed_mph = gear === "R" ? 2 : 0; break;
      case "sim.drive": case "sim.drive_slow": case "sim.drive_moderate": case "sim.drive_fast": case "sim.stop":
        style = { "sim.drive": "loop", "sim.drive_slow": "slow", "sim.drive_moderate": "moderate",
                  "sim.drive_fast": "fast", "sim.stop": "stop" }[cmd.cmd];
        styleT = 0; manualGear = false; S.ui.sim_drive = style;
        if (style !== "loop" && style !== "stop") gear = "D";
        break;
      case "sim.key":
        S.io.acc = !S.io.acc;
        if (!S.io.acc) { countdown = 30; buildReport(); S.nas.waiting += 1; S.power = { state: "shutting_down", seconds_left: 30 };
                         S.alerts.active = []; }
        else { S.power = { state: "on", seconds_left: null }; trailerReset(); }
        break;
      case "power.keep":       // "Keep showing" (the real Pi keeps itself on for 15 min max)
        if (S.power.state === "shutting_down") { countdown = 900; S.power = { state: "holding", seconds_left: 900, hold_limit_min: 15 }; }
        break;
      case "power.shutdown_now":
        if (S.power.state === "shutting_down" || S.power.state === "holding") S.power = { state: "off", seconds_left: 0 };
        break;
      case "ui.ping": return;   // crash watchdog ping: the preview page is alive
      // ---- Steering-wheel buttons (same rules as hamish/wheel.py)
      case "wheel.learn":
        if (S.settings.locked) { S.wheel.message = "Wheel setup is locked while driving"; break; }
        Object.assign(S.wheel, { learning: true, captured: null, message: "Press and hold a wheel button (Wheel btn on the sim bar)" });
        break;
      case "wheel.assign": {
        const w = S.wheel, label = (w.actions.find(([k]) => k === cmd.action) || [0, "nothing"])[1];
        if (!w.learning || !w.captured) break;
        w.buttons = w.buttons.filter((b) => Math.abs(b.reading - w.captured.reading) > 150);
        if (cmd.action !== "none") w.buttons.push({ wire: 1, reading: w.captured.reading, action: cmd.action, label });
        Object.assign(w, { captured: null, message: `Saved: ${label}. Press the next button, or tap Done.` });
        break;
      }
      case "wheel.forget": S.wheel.buttons.splice(cmd.index, 1); break;
      case "wheel.done": Object.assign(S.wheel, { learning: false, captured: null, message: "" }); break;
      case "sim.wheel": {   // pretend a wheel button was pressed (6 pretend buttons, in turn)
        const readings = [600, 1200, 1800, 2400, 3000, 3500];
        wheelPress = (wheelPress + 1) % readings.length;
        const reading = readings[wheelPress];
        if (S.wheel.learning) { S.wheel.captured = { wire: 1, reading }; break; }
        const b = S.wheel.buttons.find((x) => Math.abs(x.reading - reading) <= 150);
        if (!b) { S.wheel.message = `Wheel button (reading ${reading}) not learned yet`; break; }
        if (b.action === "volume_up") m.volume = Math.min(100, m.volume + 4);
        else if (b.action === "volume_down") m.volume = Math.max(0, m.volume - 4);
        else if (b.action === "mute") m.volume = m.volume ? 0 : 40;
        else if (b.action === "next" || b.action === "prev") handle({ cmd: b.action === "next" ? "music.next" : "music.prev" });
        else if (b.action === "play_pause") handle({ cmd: "music.toggle" });
        else if (b.action === "source") {
          const names = m.sources.map(([n]) => n);
          setSource(names[(names.indexOf(m.source) + 1) % names.length]);
        } else if (b.action === "answer_hangup") handle({ cmd: S.phone.calls.some((c) => c.state === "incoming") ? "phone.answer" : "phone.hangup" });
        break;
      }
      case "sim.tire": {   // let air out of a pretend tire (low-tire warning under 30 psi)
        const tire = S.tpms.tires[1];
        tire.psi = tire.psi < 30 ? 35.2 : 26.5;
        break;
      }
    }
    // Tire numbers and the FM station's own name (RDS), like the real unit
    const known = S.tpms.tires.map((x) => x.psi);
    S.tpms.lowest_psi = Math.min(...known);
    S.tpms.low = known.filter((p) => p < S.tpms.low_psi);
    S.radio.station = S.radio.playing ? (STATIONS[S.radio.freq.toFixed(1)] || `FM ${S.radio.freq.toFixed(1)}`) : "";
    S.radio.radiotext = S.radio.playing ? "Pretend radio: the station's own name and song text show here" : "";
    push();
  }
  let wheelPress = -1;
  let openDoors = [];   // pretend open doors for S.bus (sim.door)
  const STATIONS = { "93.1": "WXRT", "101.1": "WKQX", "104.3": "WJMK" };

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

  // Preview only: a "Door" button on the simulator bar, next to Headlights
  window.addEventListener("load", () => {
    const lights = document.getElementById("sim-lights");
    if (!lights) return;
    const b = document.createElement("button");
    b.textContent = "Door"; b.dataset.sim = "sim.door"; b.id = "sim-door";
    lights.after(b);
  });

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
