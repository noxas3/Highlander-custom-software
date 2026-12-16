# How the head unit software fits together

## The big picture

```
                         Raspberry Pi (4 now, 5 later)
  +--------------------------------------------------------------------------+
  |  Chromium (kiosk, full screen)          LIVI (CarPlay window, placed      |
  |   ui/index.html + app.js                  over the main area by labwc)    |
  |        ^   |                                    ^                         |
  |  state |   | taps (websocket JSON)              | USB                     |
  |        |   v                                    |                         |
  |  hamish (Python, asyncio, one process)          |                         |
  |   StateStore <-- ObdService ------ can0 ------------> OBD2 port (CAN)     |
  |              <-- ClimateService -- USB serial ---+--> Pico board          |
  |              <-- CameraService (reverse from Pico)                        |
  |              <-- MusicService --- mpv --> USB DAC --> amplifier           |
  |              <-- PowerService (key from Pico)                             |
  |              <-- CarPlayManager -- starts LIVI, shows/hides its window    |
  +--------------------------------------------------------------------------+
                                                     |
       Pico board: LIN to A/C amplifier + factory panel, bypass relay,
       key/reverse inputs, amp + camera power, Pi power, cabin sensors
```

## Decisions made (and why)

**One Python program, not many.** Every service is an `asyncio` task in one
process. They share a `StateStore`, and the screen gets a copy of it on every
change. It's simpler to install, debug and understand than several services
talking to each other, and a Pi 4 has plenty of power for it. Python was
picked over Node/Electron because python-can is the most mature CAN library
on Linux, and the code reads more easily for a beginner.

**The screen is a plain web page, not a React/Electron app.** No build step,
no `node_modules`: edit `ui/app.js`, reload, done. Chromium in kiosk mode is
well supported on the Pi. The page is "dumb": it shows the state and sends
taps, so all the logic is in Python where it's tested.

**CarPlay is LIVI in its own window.** LIVI (the successor to
react-carplay, now written in Rust) already does the hard part: talking to
the Carlinkit dongle, decoding video, audio and the microphone. Rather than
fork it, we run it as-is and have the window manager (labwc) place its
window over the main area. The status panel and climate bar stay visible
around it. The program hides CarPlay when the camera or a shutdown message
needs the screen.

**OBD2 is done by hand on top of python-can.** Instead of a library like
python-OBD (made for ELM327 serial adapters), we send the standard requests
directly on the CAN bus. It's ~200 lines, it's fast (no ELM327 in the
middle), and it shows exactly what is going on. Multi-frame answers (lots of
fault codes) are handled by a small ISO-TP helper.

**The Pico does everything time-critical or safety-related.** The A/C
amplifier expects an answer within milliseconds, every time, and Linux can
pause or crash. So the Pico answers the LIN bus, holds the last climate
settings if the Pi dies, owns the bypass relay, reads the key and reverse
wires, switches amp/camera/Pi power, and makes sure the Pi shuts down
cleanly. The Pi only sends wishes ("SET FAN 3") and displays what the car
reports. If the Pico itself dies, the relay drops back to factory wiring.

**The screen shows what the car reports, not what we asked for.** A
command only changes the screen once the Pico reports the car actually did
it. So the screen can't lie about the climate.

**Software AUTO climate on a manual system.** A PI controller works out a
target vent temperature from how far the cabin is from the setpoint; the
blend knob is nudged until the vent probe matches it. Fan, vents, A/C and
recirculation follow simple rules a factory AUTO system uses (no cold air
from a cold engine, A/C to dry humid air, defrost always wins, touching one
control takes only that control out of AUTO). It's tested against a simple
cabin heat model in hot-summer and freezing-winter scenarios.

**Simulation mode everywhere.** `--sim` swaps every piece of hardware for a
pretend one: a virtual CAN bus with a fake engine computer, a fake Pico with
a cabin temperature model, a drawn camera picture and a silent music player.
The real code paths run unchanged, which is what the tests use.

## Safety and fail-safes

| If this fails... | ...this happens |
|---|---|
| Head unit program crashes | systemd restarts it in 2 s. The Pico keeps the climate as it was. |
| Pi freezes | Pico keeps the climate. At key-off, the Pico asks the Pi to shut down (GPIO), then cuts power. |
| Pico crashes or hangs | The relay pulse stops, relay drops to factory wiring in ~0.15 s; watchdog resets the Pico. |
| USB to the Pico unplugged | Screen shows "Climate offline: use the backup panel". |
| CAN / OBD unplugged | Screen shows "OBD offline"; it keeps retrying. |
| Pi needs defrost and isn't running | Hidden backup defrost button on the Pico works on its own. |
| Key off | Amp off at once (no thump), drive report on screen for 30 s ("Keep showing" holds it up to 15 min), clean shutdown, then everything off (< 20 uA). |
| Key back on during countdown | Cancelled, nothing lost. |

## The Pi <-> Pico protocol

Plain text lines over USB serial, so you can test it by typing in a serial
terminal. Full list in `hamish/climate/protocol.py` and
`firmware/pico_interceptor/src/host_proto.h`. Example:

```
Pi -> Pico:   SET FAN 3
Pico -> Pi:   OK
Pico -> Pi:   STATUS fan=3 blend=55 mode=face ac=1 recirc=0 rdef=0 rear=0 cabin=72.4 hum=41 vent=55.1 acc=1 rev=0 bypass=0 lin=ok
```

## Pico pins

These match the schematic (`electronics/kicad/design.py`, "controller"
sheet). The source of truth in code is `firmware/pico_interceptor/src/config.h`.
