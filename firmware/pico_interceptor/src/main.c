/*
 * main.c - Hamish's climate interceptor and power controller (Raspberry Pi Pico).
 *
 * WHAT THIS BOARD DOES
 *   1. Climate: sits on the LIN wire between the A/C amplifier and the
 *      factory climate panel, and answers the amplifier as if it were the
 *      panel, using the settings the Pi's touchscreen asks for.
 *   2. Power: watches the key, switches the amp and camera, and makes sure
 *      the Pi shuts down cleanly before its power is cut.
 *   3. Trailer light check: watches the trailer plug's running-light, left
 *      and right wires and sorts each into off / on / flashing (trailer.c).
 *   4. Reports everything to the Pi over USB serial, 5 times a second, plus
 *      a "SWC <wire> <reading>" line whenever a wheel button settles (swc.c).
 *   5. Parked: goes into deep sleep (sleep.c) and wakes on the key or the
 *      driver's door. Hot day: holds the Pi off until the box cools.
 *      Frozen Pi: power-cycles it (power_logic.c tells the whole story).
 *
 * TWO MODES
 *   SNIFF (the default after flashing, and the SAFE one):
 *     The bypass relay is released, so the factory panel talks straight to
 *     the amplifier as if we weren't there. We only LISTEN and print every
 *     LIN frame over USB ("LIN 0A 03 37 01 00 00 00 00 00"). Use this to
 *     decode Hamish's frames: press each button and see what changes.
 *   RUN:
 *     The relay switches us into the line and we act as the panel.
 *     Only use RUN after the frame IDs and byte layout in config.h and
 *     climate_map.c have been filled in from sniffing.
 *   Switch by typing "MODE RUN" / "MODE SNIFF" in a serial terminal.
 *
 * SAFETY
 *   * The relay is held in only while GP6 keeps toggling. If this program
 *     hangs or crashes, the toggling stops and the relay drops back to the
 *     factory wiring within ~0.15 s. The hardware watchdog also resets a
 *     hung Pico.
 *   * The hidden defrost button works without the Pi.
 *   * If the Pi stops talking, we keep the last settings.
 *
 * WHO RUNS WHERE
 *   Core 0: USB serial, car-side LIN (must answer within milliseconds),
 *           relay pulse, power logic, sensors.
 *   Core 1: panel-side LIN (slow, blocking reads of the real panel).
 */
#include <math.h>
#include <stdio.h>
#include <string.h>

#include "climate_map.h"
#include "config.h"
#include "hardware/gpio.h"
#include "hardware/sync.h"
#include "hardware/watchdog.h"
#include "host_proto.h"
#include "lin_bus.h"
#include "pico/multicore.h"
#include "pico/stdlib.h"
#include "power_logic.h"
#include "sensors.h"
#include "sleep.h"
#include "swc.h"
#include "trailer.h"

/* ---------------------------------------------------------------- state */
static lin_port_t car_lin;    /* UART0: toward the A/C amplifier */
static lin_port_t panel_lin;  /* UART1: toward the factory panel */

static bool run_mode = false;           /* false = SNIFF (safe default)            */
static climate_settings_t want;         /* what the screen (or real panel) wants   */
static climate_settings_t reported;     /* what the A/C amplifier says it's doing  */
static press_state_t presses;
static board_inputs_t inputs;
static power_machine_t power;

/* Shared between the two cores; guarded by this lock */
static spin_lock_t *share_lock;
static panel_input_t shared_panel;      /* written by core 1, read by core 0 */
static climate_settings_t shared_reported; /* written by core 0, read by core 1 */

static uint32_t last_pi_heartbeat_ms;
static bool pi_heartbeat_seen;   /* a heartbeat has arrived since the Pi was last powered on */

#if ENABLE_TRAILER
/* The three trailer plug wires: running lights, left, right */
static trl_channel_t trl_tail, trl_left, trl_right;
#endif

/*
 * True only once the relay has had time to switch us into the line.
 * Until then the real panel and the amp are still wired together, so we
 * must NOT transmit on either side (we'd talk over the real panel).
 * Read by core 1, so it's volatile.
 */
static volatile bool in_line = false;
#define RELAY_SETTLE_MS 300

static uint32_t now_ms(void) { return to_ms_since_boot(get_absolute_time()); }

/* ------------------------------------------------------- output pins */
static void output_pin(unsigned pin, bool value)
{
    gpio_init(pin);
    gpio_set_dir(pin, GPIO_OUT);
    gpio_put(pin, value);
}

/* GP11 is OPEN-DRAIN: either pull low, or let go (input). Never drive high. */
static void set_pi_shutdown_request(bool request)
{
    if (request) {
        gpio_put(PIN_PI_SHUTDOWN_REQ, 0);
        gpio_set_dir(PIN_PI_SHUTDOWN_REQ, GPIO_OUT);
    } else {
        gpio_set_dir(PIN_PI_SHUTDOWN_REQ, GPIO_IN);  /* float: the Pi's pull-up holds it high */
    }
}

static void apply_power_outputs(const power_outputs_t *o)
{
    gpio_put(PIN_AMP_ON, o->amp_on);
    gpio_put(PIN_CAM_EN, o->cam_en);
    gpio_put(PIN_PI_OFF, o->pi_off);
    set_pi_shutdown_request(o->shutdown_req);
    gpio_put(PIN_LATCH_HOLD, o->latch_hold);  /* going low switches EVERYTHING off */
}

/* ---------------------------------------------------- USB line input */
/* Collect characters from USB until a full line has arrived */
static bool read_usb_line(char *line, size_t size)
{
    static char buf[64];
    static size_t len = 0;
    int c;
    while ((c = getchar_timeout_us(0)) != PICO_ERROR_TIMEOUT) {
        if (c == '\n' || c == '\r') {
            if (len == 0) continue;
            buf[len] = '\0';
            snprintf(line, size, "%s", buf);
            len = 0;
            return true;
        }
        if (len < sizeof buf - 1) buf[len++] = (char)c;
    }
    return false;
}

static void handle_pi_line(const char *line)
{
    char err[40];
    climate_settings_t before = want;
    host_cmd_t cmd = host_parse_line(line, &want, err, sizeof err);
#if !ENABLE_CLIMATE
    /* Climate control is switched off at build time: refuse anything that would drive it */
    if (cmd == CMD_SET || cmd == CMD_MODE_RUN) {
        want = before;
        printf("ERR climate control disabled in this firmware (ENABLE_CLIMATE 0)\n");
        return;
    }
#else
    (void)before;
#endif
    switch (cmd) {
    case CMD_SET:       printf("OK\n"); break;
    case CMD_HEARTBEAT: last_pi_heartbeat_ms = now_ms(); pi_heartbeat_seen = true; break;
    case CMD_SHUTDOWN:  printf("OK\n"); break;  /* informational: we wait for the "halted" pin */
    case CMD_HOLD:      /* drive report kept on screen after key off */
        if (power_hold(&power, now_ms())) printf("OK\n");
        else printf("ERR hold refused (key on, already shutting down, or 15 min limit)\n");
        break;
    case CMD_MODE_SNIFF: run_mode = false; printf("OK sniff mode: relay released, listening only\n"); break;
    case CMD_MODE_RUN:   run_mode = true;  printf("OK run mode: acting as the climate panel\n"); break;
    case CMD_ERROR:     printf("ERR %s\n", err); break;
    case CMD_NONE:      break;
    }
}

/* ---------------------------------------------------------- core 1 */
/*
 * Panel side, every 50 ms: tell the real panel what the amp is doing (so
 * its lights match), then ask for its knobs and buttons.
 */
__unused static void core1_panel_loop(void)  /* only started when ENABLE_CLIMATE is 1 */
{
    uint8_t frame[LIN_FRAME_LEN];
    while (true) {
        if (!in_line) {          /* bypassed (sniff mode / key off): stay silent */
            sleep_ms(10);
            continue;
        }
        climate_settings_t r;
        uint32_t irq = spin_lock_blocking(share_lock);
        r = shared_reported;
        spin_unlock(share_lock, irq);

        encode_amp_status(&r, frame);
        lin_master_write(&panel_lin, LIN_ID_AMP_STATUS, frame, LIN_FRAME_LEN);
        sleep_ms(5);

        panel_input_t p = {.present = false, .mode_button = -1};
        if (lin_master_read(&panel_lin, LIN_ID_PANEL_BUTTONS, frame, LIN_FRAME_LEN, 15000)) {
            decode_panel_reply(frame, &p);
        }
        irq = spin_lock_blocking(share_lock);
        shared_panel = p;
        spin_unlock(share_lock, irq);
        sleep_ms(45);
    }
}

/* ---------------------------------------------------------- car side */
static void service_car_lin(void)
{
    lin_event_t ev = lin_slave_poll(&car_lin);
    uint8_t id = car_lin.pid & 0x3F;

    if (!in_line) {
        /* SNIFF (or relay not switched in yet): print every complete frame, never transmit */
        if (ev == LIN_EV_FRAME) {
            printf("LIN %02X", id);
            for (int i = 0; i < car_lin.count; i++) printf(" %02X", car_lin.data[i]);
            printf("\n");
        }
        return;
    }

    if (ev == LIN_EV_HEADER && id == LIN_ID_PANEL_BUTTONS) {
        /* The amp is asking "panel, what are your buttons?" - answer NOW */
        uint8_t reply[LIN_FRAME_LEN];
        build_panel_reply(&presses, &want, &reported, reply);
        lin_slave_respond(&car_lin, reply, LIN_FRAME_LEN);
    } else if (ev == LIN_EV_FRAME && id == LIN_ID_AMP_STATUS) {
        /* The amp told us what it's doing */
        if (decode_amp_status(car_lin.data, &reported)) {
            uint32_t irq = spin_lock_blocking(share_lock);
            shared_reported = reported;
            spin_unlock(share_lock, irq);
        }
    }
}

/* ---------------------------------------------------------------- main */
int main(void)
{
    stdio_init_all();  /* USB serial to the Pi */

    /* Hold our own power on first thing (the latch drops if we don't) */
    output_pin(PIN_LATCH_HOLD, 1);
    output_pin(PIN_AMP_ON, 0);        /* amp waits until we've seen the key */
    output_pin(PIN_CAM_EN, 0);
    output_pin(PIN_RELAY_PULSE, 0);
    output_pin(PIN_LED, 1);
    gpio_init(PIN_PI_SHUTDOWN_REQ);
    set_pi_shutdown_request(false);

    sensors_init();

    /* Work out the power state from the pins and our notes from before the
       (re)boot, BEFORE touching the Pi's power, so that waking from sleep
       never flicks a parked Pi on and a Pico reset never cuts a running Pi */
    park_memory_t park = park_memory_load();
    bool too_hot = board_temp_c() >= HEAT_HOT_C;
    power_inputs_t boot_in = {
        .acc = acc_raw(), .pi_halted = pi_halted(), .too_hot = too_hot, .reverse = reverse_raw(),
        .door_opened = door_open_raw(), .door_wake_ok = park.door_wakes < DOOR_WAKES_MAX,
    };
    power_init(&power, &boot_in, park.parked, now_ms());
    if (power.state == PWR_DOOR_WAIT) park.door_wakes++;   /* woken by the door: one wake used */
    output_pin(PIN_PI_OFF, power.state == PWR_OFF || power.state == PWR_HEAT_WAIT);  /* low = Pi on */
    lin_init(&car_lin, uart0, PIN_LIN_CAR_TX, PIN_LIN_CAR_RX, PIN_LIN_CAR_SLP_N, LIN_BAUD);
#if ENABLE_CLIMATE
    lin_init(&panel_lin, uart1, PIN_LIN_PANEL_TX, PIN_LIN_PANEL_RX, PIN_LIN_PANEL_SLP_N, LIN_BAUD);
#else
    output_pin(PIN_LIN_PANEL_SLP_N, 0);  /* panel-side LIN chip asleep: never transmits */
#endif

    want = (climate_settings_t){.fan = 0, .blend = 50, .mode = VENT_FACE};
    reported = want;
    press_init(&presses);
    inputs = (board_inputs_t){.cabin_f = NAN, .humidity_pct = NAN, .vent_f = NAN};

    share_lock = spin_lock_init(spin_lock_claim_unused(true));
#if ENABLE_CLIMATE
    multicore_launch_core1(core1_panel_loop);  /* panel side only exists with climate on */
#endif

    watchdog_enable(WATCHDOG_MS, true);

    uint32_t last_status = 0, last_sensor = 0, last_relay_us = 0, acc_changed_at = 0, relay_on_since = 0;
    bool acc_debounced = acc_raw(), acc_last_raw = acc_debounced, defrost_was_down = false;
    bool lights_debounced = lights_raw(), lights_last_raw = lights_debounced;
    uint32_t lights_changed_at = 0;
    uint32_t dim_window_at = 0;
    float dim_smooth = 100.0f;   /* dash dimmer %, smoothed so the screen doesn't flicker */
    dim_measure_start();
#if ENABLE_TRAILER
    trl_init(&trl_tail);
    trl_init(&trl_left);
    trl_init(&trl_right);
    uint32_t trl_sampled_at = 0;
#endif
    /* Steering-wheel button wires */
    swc_channel_t swc1, swc2;
    swc_init(&swc1);
    swc_init(&swc2);
    uint32_t swc_sampled_at = 0;
    /* Door edge, heat check and frozen-Pi restarts */
    bool door_was_open = door_open_raw();
    uint32_t heat_checked_at = 0;
    int frozen_restarts = 0;
    float board_c = board_temp_c();
    char line[64], status[240];

    while (true) {
        watchdog_update();
        uint32_t t = now_ms();

        /* 1. Car-side LIN: highest priority, polled every pass */
        service_car_lin();

        /* 2. Relay watchdog pulse: toggle every 1 ms while we should be in line */
        bool relay_in = run_mode && acc_debounced;
        if (relay_in && time_us_32() - last_relay_us >= RELAY_TOGGLE_US) {
            last_relay_us = time_us_32();
            gpio_xor_mask(1u << PIN_RELAY_PULSE);
        }
        if (!relay_in) relay_on_since = t;                       /* restart the settle timer */
        in_line = relay_in && (t - relay_on_since >= RELAY_SETTLE_MS);

        /* 3. Commands from the Pi */
        if (read_usb_line(line, sizeof line)) handle_pi_line(line);

        /* 4. Real panel input (from core 1) merges into "want" */
        uint32_t irq = spin_lock_blocking(share_lock);
        panel_input_t panel = shared_panel;
        spin_unlock(share_lock, irq);
        merge_real_panel(&want, &presses, &panel, &reported);

        /* 5. Hidden defrost button: windshield, max fan, A/C. Works with no Pi.
              (With climate off the factory panel is in the dash, so it isn't needed.) */
        bool defrost_down = defrost_button();
        if (ENABLE_CLIMATE && defrost_down && !defrost_was_down) {
            want.mode = VENT_DEFROST;
            want.fan = DEFROST_BUTTON_FAN;
            want.ac = true;
            printf("EVENT DEFROST_BUTTON\n");
        }
        defrost_was_down = defrost_down;

        /* 6. Key position, debounced so cranking flickers don't count */
        bool acc_now = acc_raw();
        if (acc_now != acc_last_raw) { acc_last_raw = acc_now; acc_changed_at = t; }
        if (acc_now != acc_debounced && t - acc_changed_at >= ACC_DEBOUNCE_MS) acc_debounced = acc_now;

        /* 6b. Headlights, debounced so a flash of the lights doesn't flip the theme */
        bool lights_now = lights_raw();
        if (lights_now != lights_last_raw) { lights_last_raw = lights_now; lights_changed_at = t; }
        if (lights_now != lights_debounced && t - lights_changed_at >= LIGHTS_DEBOUNCE_MS) lights_debounced = lights_now;

        /* 6c. Dash dimmer: every 50 ms, read how much of the time the dash
              lamps were lit, then start the next measurement. Smoothed over
              about half a second. */
        if (t - dim_window_at >= DIM_WINDOW_MS) {
            dim_window_at = t;
            dim_smooth += 0.1f * ((float)dim_measure_percent() - dim_smooth);
            dim_measure_start();
        }

#if ENABLE_TRAILER
        /* 6d. Trailer plug: read the three wires every 5 ms and sort each into
              off / on / flashing (trailer.c), ready for the next STATUS line */
        if (t - trl_sampled_at >= TRL_SAMPLE_MS) {
            trl_sampled_at = t;
            trl_update(&trl_tail, trl_tail_raw(), t);
            trl_update(&trl_left, trl_left_raw(), t);
            trl_update(&trl_right, trl_right_raw(), t);
        }
#endif

        /* 6e. Steering-wheel buttons: report each settled reading (swc.c) */
        if (t - swc_sampled_at >= SWC_SAMPLE_MS) {
            swc_sampled_at = t;
            int settled;
            if (swc_update(&swc1, swc_raw(1), &settled)) printf("SWC 1 %d\n", settled);
            if (swc_update(&swc2, swc_raw(2), &settled)) printf("SWC 2 %d\n", settled);
        }

        /* 6f. Box temperature once a second, with a gap between "too hot" and
              "cool enough" so it doesn't flip back and forth at the limit */
        if (t - heat_checked_at >= 1000) {
            heat_checked_at = t;
            board_c = board_temp_c();
            if (board_c >= HEAT_HOT_C) too_hot = true;
            else if (board_c < HEAT_COOL_C) too_hot = false;
        }

        /* 6g. Driver's door: we only care about the moment it opens */
        bool door_now = door_open_raw();
        bool door_opened = door_now && !door_was_open;
        door_was_open = door_now;

        /* Key on: the driver is here, so the door-wake and restart budgets start over */
        if (acc_debounced) { park.door_wakes = 0; }
        if (!acc_debounced) frozen_restarts = 0;

        /* 7. Power state machine */
        bool pi_frozen = pi_heartbeat_seen && t - last_pi_heartbeat_ms >= PI_FROZEN_MS &&
                         frozen_restarts < PI_FROZEN_RESTARTS_MAX;
        power_inputs_t pin = {
            .acc = acc_debounced, .pi_halted = pi_halted(), .too_hot = too_hot, .reverse = reverse_raw(),
            .door_opened = door_opened, .door_wake_ok = park.door_wakes < DOOR_WAKES_MAX, .pi_frozen = pi_frozen,
        };
        power_state_t before = power.state;
        power_outputs_t pout = power_step(&power, &pin, t);
        apply_power_outputs(&pout);
        if (power.state != before) {
            if (power.state == PWR_DOOR_WAIT) park.door_wakes++;
            if (before == PWR_RUNNING && power.state == PWR_RESTARTING && pi_frozen) {
                frozen_restarts++;
                printf("EVENT PI_FROZEN restarting the Pi (%d of %d)\n", frozen_restarts, PI_FROZEN_RESTARTS_MAX);
            }
            /* Note down whether we're parked, in case we reset or sleep */
            park.parked = (power.state == PWR_OFF);
            park_memory_save(&park);
        }
        if (pout.pi_off) pi_heartbeat_seen = false;   /* a Pi that is off can't be "frozen" */

        /* 7b. Parked long enough: deep sleep until the key or the door wakes us */
        if (power_should_sleep(&power, &pin, t)) {
            park.parked = true;
            park_memory_save(&park);
            gpio_put(PIN_LED, 0);
            sleep_until_woken(ENABLE_DOOR_WAKE && park.door_wakes < DOOR_WAKES_MAX && !too_hot);
        }

        /* 8. Sensors once a second */
        if (t - last_sensor >= 1000) {
            last_sensor = t;
            sensors_poll_cabin(&inputs.cabin_f, &inputs.humidity_pct);
            inputs.vent_f = sensors_vent_f();
        }

        /* 9. STATUS line to the Pi, 5 times a second */
        if (t - last_status >= STATUS_PERIOD_MS) {
            last_status = t;
            inputs.acc = acc_debounced;
            inputs.reverse = reverse_raw();
            inputs.lights = lights_debounced;
            inputs.dim_pct = (int)(dim_smooth + 0.5f);
            inputs.bypass = !in_line;
            inputs.lin_ok = (t - car_lin.last_frame_ms) < 1000;
            inputs.door = door_now;
            inputs.board_c = board_c;
#if ENABLE_TRAILER
            /* "trl=1F0": running lights, left, right (0 off, 1 on, F flashing) */
            inputs.trailer[0] = trl_state_char(trl_tail.state);
            inputs.trailer[1] = trl_state_char(trl_left.state);
            inputs.trailer[2] = trl_state_char(trl_right.state);
            inputs.trailer[3] = '\0';
#else
            inputs.trailer[0] = '\0';   /* no trailer inputs in this build: no "trl=" */
#endif
            host_format_status(status, sizeof status, run_mode ? &reported : &want, &inputs);
            printf("%s vbat=%.1f pwr=%s\n", status, (double)battery_volts(), power_state_name(power.state));
            gpio_put(PIN_LED, (t / 500) % 2);  /* slow blink = alive */
        }
    }
}
