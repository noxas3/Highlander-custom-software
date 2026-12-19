# Hamish head unit software

Software for the Raspberry Pi touchscreen in Hamish (2019 Toyota Highlander):
a Tesla-style screen with wireless CarPlay, OBD2 car data and fault codes,
backup camera, an offline music player, on-screen climate controls with a
software AUTO mode, and safe shutdown. Also the firmware for the Pico board
that controls the climate system and the power.

> **Climate controls are set aside for now** (decided 15 Dec 2026): the
> factory climate panel stays in the dash. All the climate code is kept and
> switched off by default. To bring it back: set `[climate] enabled = true`
> in the settings file (screen side), and build the Pico firmware with
> `-DHAMISH_ENABLE_CLIMATE=ON`. The Pico board is still used for power,
> key, reverse and safe shutdown.

**Everything runs on a normal computer in simulation mode**, so you can try
it and change it without the car.

## Try it on a computer (5 minutes)

You need Python 3.11 or newer.

```bash
python3 -m venv venv
source venv/bin/activate            # Windows: venv\Scripts\activate
pip install -r requirements-dev.txt
python -m hamish --sim
```

Open <http://127.0.0.1:8080> in a browser. A yellow simulator bar at the top
lets you put the pretend car in reverse, turn the key off, or press the
hidden defrost button. The pretend car also drives a 4-minute loop on its
own (it reverses out of the driveway 15 seconds in). The Drive buttons switch it
to Slow (city, with red lights), Moderate (suburban), Fast (highway) or Stop
(brakes to Park); speed, rpm and fuel use follow, so the Fuel page reacts.

Run the tests:

```bash
python -m pytest                              # Python tests
make -C firmware/pico_interceptor/test        # Pico firmware logic: 93 checks
```

## Picking up where you left off

At key-off the head unit saves what you were doing to `/opt/hamish/resume.json`
(see `hamish/resume.py`). On the next drive:

* local music that was playing carries on from the same song and spot;
* if CarPlay was on screen, it opens on CarPlay again (the phone resumes its own audio);
* the volume is a fixed startup volume or the last one used (capped at 75),
  chosen in Settings > Sound.

## Fuel page

Instant, this-drive, trip and average MPG, worked out from the car's speed and
air-flow readings (`hamish/fuel/service.py`), plus a 20-minute chart. The
estimated range uses the ~100-mile average and **keeps a hidden 20-mile
reserve**: when it shows 0 mi there are still about 20 miles of fuel left.
The reserve is deliberately never mentioned on screen or in the drive files,
so drivers treat 0 mi as empty.
Tank size, reserve and starting MPG are in the `[fuel]` section of the config.

## Drive report and NAS upload

Key off shows a drive report for 30 s (distance, MPG, a health check of
every OBD reading against healthy limits, fault codes). "Keep showing" holds
it up to 15 min; "Shut down now" skips the wait. See `hamish/report.py`.

Every drive is also saved as a text file (`hamish/datalog/logger.py`): the
report at the top, then the readings once a second, tab-separated. Files
are sent to a home NAS over SMB automatically whenever it can be reached
(usually in the driveway on home Wi-Fi), set up in **Settings > Data**:
server (IP or name, optional `:port`), share, folder, user and password.
The Pi needs your home Wi-Fi set up once (`sudo raspi-config` > Network).
The last 50 sent files stay on the Pi; unsent ones wait in
`/opt/hamish/drives/outbox/`.

## Custom startup

Booting shows the HAMISH logo in two steps, so Linux text never appears:

1. **Boot logo** (`deploy/plymouth/hamish/`): a still wordmark that fades in
   while the Pi boots. Remake the picture with `python tools/make_boot_logo.py
   --text HAMISH --sub "the Highlander" deploy/plymouth/hamish/logo.png` and run `sudo bash deploy/install.sh` again.
2. **Startup animation** (in the UI): the same wordmark animates once the head
   unit is running. Pick Animated, Simple or Off in Settings > Theme. The two
   lines of text are `startup_text` and `startup_subtext` in
   `/opt/hamish/settings.json` (20 characters max). Putting the car in reverse
   skips it at once so the camera comes up straight away.

Build the one-file browser preview (no Python needed to open it):

```bash
python tools/build_preview.py dist/preview.html
```

Take screenshots of every screen (with `python -m hamish --sim` running):

```bash
playwright install chromium   # once
python tools/screenshots.py screenshots/
```

## Phone calls (without CarPlay)

CarPlay handles calls itself. For anyone driving **without** CarPlay, the
Phone button gives hands-free calling over Bluetooth: pair the phone once
with "Hamish", then the screen has a keypad, recent calls and contacts, and
a call card (answer / decline, mute, keypad, hang up) that pops up over any
screen. Local music pauses during a call and picks up again after.

On the Pi it uses PipeWire's own hands-free support (version 1.4 or newer,
so Raspberry Pi OS "Trixie"), BlueZ obexd for contacts, and a microphone
(a USB mic, or a USB sound card with a mic input). `install.sh` sets it all
up, including a fix so the Pi's built-in Bluetooth chip passes call audio
to Linux. If calls connect but are silent, a USB Bluetooth dongle is the
fallback. In the simulator, the **Ring** button makes a call come in.

## Trailer light check

With the hitch inputs fitted (electronics rev F: a plug-in Y-splitter at
the trailer plug feeds three spare opto inputs on the Pico), the screen can
tell whether power is reaching the trailer plug. Tap the Towing chip in the
status panel, or **Trailer lights** on the Fuel page, for a light check:
turn on the headlights, signal left, signal right and press the brake, and
each step ticks once the plug shows it. While Towing mode is on, a warning
comes up if Hamish is signalling, braking or has its lights on but that
plug wire stays dead for 3 seconds (`hamish/trailer/service.py`).

It sees power at the plug, not the trailer's own bulbs, so still walk round
the trailer. Once the inputs are wired, switch it on in the settings file:

```toml
[trailer]
enabled = true
```

In the simulator, the **Trailer** buttons on the simulator bar work the turn
signals, hazards and brake, and **Break left wire** pretends the plug's left
wire has died.

## Reliability and car features (18 Dec 2026)

* **Parked**: the Pico deep-sleeps (~1 mA) and wakes on the key or the
  driver's door. **Door wake** boots the Pi early (needs the door-switch wire
  on GP7 through a diode, see `firmware/pico_interceptor/src/config.h`).
* **Hot day**: key-on with the box over 55 °C keeps the Pi and screen off
  until under 45 °C (reverse gear or 10 min starts it anyway).
* **Crash watchdog**: systemd restarts a frozen program, a frozen page
  restarts the browser, the hardware watchdog reboots a locked Pi, and the
  Pico power-cycles a Pi that's gone silent while driving (`hamish/watchdog.py`).
* **Record and replay**: every drive is recorded to `/opt/hamish/recordings`;
  `python -m hamish --replay FILE --speed 4` plays it back at a desk.
* **Read-only SD card**: `deploy/readonly-sd.sh`, see `docs/READONLY_SD.md`.
* **CarPlay locked to LIVI 8.3.0**: `deploy/install-livi.sh`.
* **Steering-wheel buttons**: Settings > Wheel learns each button.
* **Transmission temp**: a backup request (0x21 0x82) and a VIN read that
  picks which request to try first.
* **Tire pressures**: a second RTL-SDR stick + rtl_433 (`[tpms] enabled`).
* **Echo cancelling** for calls: `deploy/pipewire/hamish-echo-cancel.conf`.
* **FM station names** (redsea) and **even loudness** between songs.

## What's in here

| Folder | What it is |
|---|---|
| `hamish/` | The head unit program (Python). Start with `app.py`, which wires everything together. |
| `hamish/obd/` | OBD2 over the CAN bus: live data, read and clear fault codes |
| `hamish/climate/` | Talking to the Pico, and the software AUTO climate (`auto.py`) |
| `hamish/camera/` | When to show the backup camera, and getting its pictures |
| `hamish/music/` | Finding songs and playing them with mpv |
| `hamish/phone/` | Hands-free calls over Bluetooth, contacts and recent calls |
| `hamish/power/` | Key-off countdown and safe shutdown |
| `hamish/carplay/` | Starting LIVI (CarPlay) and placing its window |
| `hamish/trailer/` | Trailer light check: is power reaching the trailer plug? |
| `hamish/sim/` | The pretend car: engine computer, climate board, cabin temperature |
| `ui/` | The touchscreen page (HTML, CSS, JavaScript; no build step) |
| `firmware/pico_interceptor/` | Pico firmware in C (climate LIN interceptor + power control) |
| `deploy/` | Files to install it on the Pi |
| `hamish/settings/` | Driver settings: equalizer (PipeWire), colour themes, screen layout; locked while driving |
| `hamish/update/` | Software updates from GitHub or USB, with automatic rollback |
| `docs/ARCHITECTURE.md` | How it all fits together, and why |
| `docs/UPDATES.md` | How updates work, making a release, Pi setup for updates |
| `tests/` | Automated tests |

## Installing on the Pi

1. Flash Raspberry Pi OS (64-bit, with desktop) to the SD card.
2. Copy this folder to the Pi and run `sudo bash deploy/install.sh`.
3. Add `deploy/config.txt.snippet` to `/boot/firmware/config.txt`.
4. Install LIVI from <https://github.com/f-io/LIVI/releases> and put its
   path in `/etc/hamish/hamish.toml`.
5. Turn on desktop autologin (`sudo raspi-config` > System > Boot), reboot.
6. Once it all works, turn on the read-only file system
   (`raspi-config` > Performance > Overlay file system) so power cuts can't
   corrupt the SD card.

## Building the Pico firmware

```bash
git clone -b 2.1.1 https://github.com/raspberrypi/pico-sdk ~/pico-sdk
(cd ~/pico-sdk && git submodule update --init lib/tinyusb)
export PICO_SDK_PATH=~/pico-sdk
cmake -S firmware/pico_interceptor -B build/pico -DPICO_BOARD=pico   # pico2 for a Pico 2; add -DHAMISH_ENABLE_CLIMATE=ON for climate
make -C build/pico -j4
```

Hold BOOTSEL on the Pico, plug it in, and copy `build/pico/hamish_interceptor.uf2`
to the drive that appears.

With climate off (the default build), the relay is never switched in and
SET / MODE RUN commands are refused. The default build also reads the
trailer plug inputs (GP4, GP5, GP22); the climate build leaves them out,
because the climate add-on needs GP4 and GP5. **The firmware starts in SNIFF mode, which is safe**: the relay leaves the
factory climate panel wired straight to the car, and the Pico only listens
and prints every LIN frame. That's step 1 of the plan (decode Hamish's
climate messages). Only type `MODE RUN` after the frame IDs in `config.h`
and the byte layout in `climate_map.c` have been filled in from sniffing.

## What still needs the real car

These parts are written but can only be finished or confirmed in Hamish:

* **Climate frame IDs and byte layout**: placeholders until sniffed. It's
  also still unconfirmed whether the manual panel uses LIN at all (count the
  wires in its plug: 3 to 6 = LIN, 15+ = direct wiring, which would need a
  different Pico back end).
* **LIVI**: its window app id and exact placement need checking on the Pi.
* **Camera guide lines**: positions in `ui/index.html` need lining up with
  Hamish's real camera.
* **Steering wheel buttons**: learned on screen (Settings > Wheel); the two
  wires (radio plug pins 21/22, ground 23) still need checking with a meter.
* **Door wake**: the driver's door-switch wire needs finding and confirming
  it drops to 0 V when the door opens.
* **Transmission temp**: neither request is confirmed on Hamish yet.
* **Vent temperature probe (DS18B20)**: driver not written yet; AUTO works
  without it, a little less precisely.
* **Phone calls**: written against PipeWire's Telephony service and BlueZ
  obexd, not yet tried with a real phone. Needs a microphone placed near
  the driver (headliner or A-pillar) to sound good.
* **Which OBD2 values Hamish supports**: the software stops asking for ones
  the car doesn't answer.
* **Trailer light check**: which trailer plug Hamish has (4-way flat or
  7-way) and where its converter box sits, and whether Hamish broadcasts
  its turn signals and brake on the CAN bus we listen to (the message IDs
  come from other Toyotas). Without those broadcasts, only the running
  lights are judged.
