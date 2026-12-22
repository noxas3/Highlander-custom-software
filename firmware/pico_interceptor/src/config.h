/*
 * config.h - every pin number, timing and "magic number" in one place.
 *
 * If the schematic changes, this is the only file that needs editing.
 *
 * The board sits between Hamish's A/C amplifier (the climate computer) and
 * the factory climate panel, on the panel's LIN wire:
 *
 *   A/C amplifier --LIN-- [transceiver A]  PICO  [transceiver B] --LIN-- factory panel
 *                    \_________ normally-closed bypass relay ________/
 *
 * Transceiver A ("car side"): the amplifier is the LIN master. It sends a
 *   header asking "panel, what are your buttons?" and we answer as if we
 *   were the panel.
 * Transceiver B ("panel side"): WE act as the master toward the real panel,
 *   so a connected panel still works (its presses are merged with the screen's).
 * Bypass relay: un-powered = A and B wired straight together = stock car.
 */
#ifndef HAMISH_CONFIG_H
#define HAMISH_CONFIG_H

/* ------------------------------------------------------------ pins
 * Matches the schematic (electronics/kicad/design.py, sheet "controller").
 * "ACTIVE LOW" inputs come through NPN inverters: 0 V on the Pico pin
 * means the car wire is at 12 V.
 */
#define PIN_LIN_CAR_TX       0   /* UART0 TX -> transceiver A (car side, we act as the PANEL) */
#define PIN_LIN_CAR_RX       1   /* UART0 RX <- transceiver A                                  */
#define PIN_LIN_CAR_SLP_N    2   /* transceiver A sleep pin, high = awake                       */
#define PIN_LIN_PANEL_SLP_N  3   /* transceiver B sleep pin, high = awake                       */
#define PIN_LIN_PANEL_TX     4   /* UART1 TX -> transceiver B (panel side, we act as the A/C amp, master) */
#define PIN_LIN_PANEL_RX     5   /* UART1 RX <- transceiver B                                  */
#define PIN_RELAY_PULSE      6   /* relay WATCHDOG: must keep toggling (>= 500 Hz) or the relay
                                    drops to straight-through bypass in ~0.15 s. Toggle in
                                    software from the main loop, never with hardware PWM, so a
                                    hung program also drops the relay. */
#define PIN_DEFROST_BUTTON   7   /* climate add-on only: hidden backup defrost button to GND      */
#define PIN_DOOR_N           7   /* main build: driver's door switch wire, ACTIVE LOW (0 V = door open).
                                    Wire: car door-switch wire -> Schottky diode (stripe toward the CAR
                                    wire) -> GP7, Pico pull-up on. Draws nothing while parked, unlike an
                                    opto. Same pin as the add-on's defrost button, so not in that build. */
#define PIN_I2C_SDA          8   /* I2C0 -> SHT41 cabin temperature/humidity                     */
#define PIN_I2C_SCL          9
#define PIN_VENT_PROBE       10  /* DS18B20 1-Wire vent temperature probe                         */
#define PIN_PI_SHUTDOWN_REQ  11  /* OPEN-DRAIN ONLY: drive low (or float). Low = ask the Pi to shut
                                    down (Pi: dtoverlay=gpio-shutdown on its GPIO6)               */
#define PIN_PI_HALTED        12  /* high = Pi has finished shutting down (Pi: gpio-poweroff GPIO26) */
#define PIN_PI_OFF           13  /* HIGH = switch Pi + hub + screen regulators OFF                */
#define PIN_CAM_EN           14  /* high = backup camera 12 V on (Rev E: relay module, high trigger) */
#define PIN_AMP_ON           15  /* high = amplifier remote-on (Rev E: relay module, high trigger) */
#define PIN_LATCH_HOLD       16  /* high right after boot; low as the VERY LAST shutdown step
                                    (lets the whole unit's power latch switch off)                */
#define PIN_ACC_N            17  /* ACC (key in accessory/on), ACTIVE LOW                         */
#define PIN_REVERSE_N        18  /* reverse gear, ACTIVE LOW                                      */
#define PIN_IG_N             19  /* ignition (engine run position), ACTIVE LOW                    */
#define PIN_ILL_N            20  /* ILL+ tap J4 (radio plug pin to be found with a meter): lights on, ACTIVE LOW */
#define PIN_DASH_DIM         21  /* ILL- tap (dash dimmer, PWM): pin HIGH = dash lamps lit. Must stay on an
                                    ODD pin: the RP2040 can only time a signal on a PWM "B" input */
#define PIN_LED              25  /* Pico's on-board LED                                           */
#define PIN_VBAT_ADC         26  /* ADC0: battery volts = pin volts x 5.0                         */
#define PIN_SWC1_ADC         27  /* ADC1: steering wheel buttons 1 (calibrate in the car)         */
#define PIN_SWC2_ADC         28  /* ADC2: steering wheel buttons 2                                */
#define VBAT_DIVIDER         5.0f   /* Rev E: 0-25 V sensor module, 30k/7.5k */

/* ------------------------------------------------------------ features
 * ENABLE_CLIMATE: on-screen climate control is SET ASIDE for now (Trae,
 * 15 Dec 2026). The factory climate panel stays in the dash.
 *   0 = the board only does power, key, reverse and sensors. The relay is
 *       never switched in, the panel-side LIN chip sleeps, SET commands are
 *       refused, and "MODE RUN" is refused. "MODE SNIFF" (listen only)
 *       still works, in case you want to log the climate bus for later.
 *   1 = the full climate interceptor, as designed.
 */
#ifndef ENABLE_CLIMATE
#define ENABLE_CLIMATE 0
#endif

/*
 * ENABLE_TRAILER: the trailer light check (schematic rev F, 18 Dec 2026).
 * Reads the trailer plug's running-light, left and right wires (through
 * opto board U34) and reports each as off / on / flashing ("trl=" in the
 * STATUS line, see trailer.h). Its left and right inputs are GP4/GP5, which
 * the climate add-on needs for the panel-side LIN, so it is left out
 * whenever ENABLE_CLIMATE is on.
 */
#ifndef ENABLE_TRAILER
#  if ENABLE_CLIMATE
#    define ENABLE_TRAILER 0
#  else
#    define ENABLE_TRAILER 1
#  endif
#endif
#if ENABLE_TRAILER && ENABLE_CLIMATE
#  error "The trailer inputs (GP4/GP5) and the climate add-on's panel-side LIN use the same pins"
#endif

/* Trailer plug inputs (only with ENABLE_TRAILER). All ACTIVE LOW: the opto
   pulls the pin low while the wire at the plug has 12 V on it. */
#define PIN_TRL_LEFT_N       4   /* left stop/turn (yellow)  - same pin as the add-on's LIN B TX */
#define PIN_TRL_RIGHT_N      5   /* right stop/turn (green)  - same pin as the add-on's LIN B RX */
#define PIN_TRL_TAIL_N       22  /* running lights (brown)                                    */

/*
 * ENABLE_DOOR_WAKE: start booting the Pi when the driver's door opens
 * (18 Dec 2026). Needs the door wire on GP7 (see PIN_DOOR_N). Left out of a
 * climate build, which uses GP7 for the defrost button.
 */
#ifndef ENABLE_DOOR_WAKE
#  define ENABLE_DOOR_WAKE (!ENABLE_CLIMATE)
#endif
#if ENABLE_DOOR_WAKE && ENABLE_CLIMATE
#  error "The door wire and the climate add-on's defrost button use the same pin (GP7)"
#endif

/* ------------------------------------------------------------ LIN */
#define LIN_BAUD            19200  /* RAV4 precedent; CONFIRM on Hamish when sniffing */

/*
 * Frame IDs. THESE ARE PLACEHOLDERS.
 * Hamish's real IDs must be found with the sniff mode first (see README):
 * plug in, type "MODE SNIFF" in a serial terminal, press every button and
 * watch which frame changes.
 */
#define LIN_ID_PANEL_BUTTONS   0x0A  /* amp asks, panel answers: buttons and knobs   */
#define LIN_ID_AMP_STATUS      0x0B  /* amp sends: what it is doing (for the display) */
#define LIN_FRAME_LEN          8     /* data bytes per frame (also to be confirmed)    */

/* ------------------------------------------------------------ timing (ms) */
#define STATUS_PERIOD_MS        200    /* STATUS line to the Pi, 5 per second          */
#define PI_HEARTBEAT_TIMEOUT_MS 3000   /* Pi silent this long = "Pi not running"       */
#define ACC_DEBOUNCE_MS         500    /* ignore flickers while cranking               */
#define LIGHTS_DEBOUNCE_MS      1000   /* lights must stay on/off 1 s before the theme changes */
#define DIM_WINDOW_MS           50     /* measure the dash dimmer signal over 50 ms at a time */
#define PI_SELF_SHUTDOWN_MS     60000  /* key off: the Pi's own 30 s drive-report countdown should finish
                                          before this. If not, we pull the shutdown-request line low. */
#define MAX_KEY_OFF_HOLD_MS     900000 /* "Keep showing" (HOLD) can keep the Pi on at most 15 min after
                                          key off, so the screen can't drain the battery             */
#define PI_HALT_TIMEOUT_MS      60000  /* after asking, wait this long for "halted", then cut anyway */
#define PI_HALT_SETTLE_MS       2000   /* after "halted", wait for the SD card to finish            */
#define PI_HALTED_RUNNING_MS    1000   /* key on, but the Pi says "halted" for this long without a break:
                                          it had already started shutting down when the key came back */
#define PI_RESTART_OFF_MS       2000   /* key came back after the Pi halted: hold it off this long,
                                          then power it back on (a halted Pi needs a power cycle)  */
#define WATCHDOG_MS             500    /* hardware watchdog: a hung Pico resets; the relay pulse
                                          stops, so the relay drops to bypass                       */
#define RELAY_TOGGLE_US         1000   /* flip the relay pulse pin every 1 ms                       */

/* Parked: deep sleep (dormant) and waking on the driver's door */
#define PARK_SLEEP_DELAY_MS     10000  /* parked (Pi off, latch released) this long -> Pico goes dormant */
#define DOOR_WAKE_MS            180000 /* door wake: Pi stays up 3 min waiting for the key            */
#define DOOR_WAKES_MAX          3      /* door wakes allowed per parking (reset when the key turns),
                                          so unloading the car doesn't boot the Pi over and over     */

/* Heat-safe start-up. Measured with the Pico's own temperature sensor,
   which sits in the same box as the Pi, behind the dash. */
#define HEAT_HOT_C              55.0f  /* at or above this at key-on: hold the Pi and screen off   */
#define HEAT_COOL_C             45.0f  /* ...until the box cools below this                        */
#define HEAT_MAX_WAIT_MS        600000 /* ...or 10 min have passed (then start anyway)              */

/* Crash watchdog, layer 3: a Pi that has stopped its heartbeat for this
   long while driving is power-cycled (systemd restarts the program long
   before this if only the program crashed). */
#define PI_FROZEN_MS            120000
#define PI_FROZEN_RESTARTS_MAX  2      /* per drive, so a broken SD card can't boot-loop forever */

/* Steering-wheel buttons (swc.c): the wheel is a resistor ladder on ADC1/ADC2 */
#define SWC_SAMPLE_MS           10     /* read both wheel-button wires every 10 ms                  */
#define SWC_STABLE_SAMPLES      3      /* same reading 3 times in a row (30 ms) = settled           */
#define SWC_STABLE_COUNTS       40     /* "same" = within 40 ADC counts                             */
#define SWC_CHANGE_COUNTS       120    /* report a settled reading that moved this far (out of 4095) */

/* Trailer light check (trailer.c) */
#define TRL_SAMPLE_MS           5      /* read the three trailer wires every 5 ms                   */
#define TRL_HOLD_MS             30     /* high at any moment in the last 30 ms = lit, so a lamp feed
                                          pulsed fast to dim it still reads as steadily on          */
#define TRL_FLASH_PERIOD_MS     1200   /* lit up twice within 1.2 s = flashing (flashers run at
                                          60-120 flashes a minute)                                   */
#define TRL_STEADY_MS           800    /* lit 0.8 s without a break = steadily on (brake or running
                                          lights); longer than one turn-signal flash, even from a
                                          slow flasher that stays lit 3/4 of each 1 s flash         */

/* Front defrost from the hidden button: always works, even with no Pi */
#define DEFROST_BUTTON_FAN      7

#endif
