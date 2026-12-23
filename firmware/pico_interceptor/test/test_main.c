/*
 * Host unit tests for the firmware's pure-logic files. These run on a
 * normal PC (no Pico needed):   make -C firmware/pico_interceptor/test
 *
 * Covers: LIN parity/checksum, the Pi command parser, the STATUS line,
 * button-press logic, the power/shutdown state machine, and the trailer
 * light check (off / on / flashing), parked sleep, door wake, heat-safe
 * start-up, the frozen-Pi restart and the wheel-button filter.
 */
#include <stdio.h>
#include <string.h>

#include "../src/climate_map.h"
#include "../src/config.h"
#include "../src/host_proto.h"
#include "../src/lin_frame.h"
#include "../src/power_logic.h"
#include "../src/swc.h"
#include "../src/trailer.h"

static int failures = 0, checks = 0;

/* CHECK(x): count a failure (with the line number) if x is false */
#define CHECK(cond)                                                     \
    do {                                                                \
        checks++;                                                       \
        if (!(cond)) {                                                  \
            failures++;                                                 \
            printf("FAIL line %d: %s\n", __LINE__, #cond);              \
        }                                                               \
    } while (0)

/* ------------------------------------------------------------ LIN maths */
static void test_lin(void)
{
    /* Known protected IDs from the LIN 2.x specification table */
    CHECK(lin_protected_id(0x00) == 0x80);
    CHECK(lin_protected_id(0x01) == 0xC1);
    CHECK(lin_protected_id(0x3C) == 0x3C);  /* diagnostic request */
    CHECK(lin_protected_id(0x3D) == 0x7D);  /* diagnostic response */
    CHECK(lin_pid_parity_ok(0xC1));
    CHECK(!lin_pid_parity_ok(0x41));        /* bad parity bits */

    /* Checksum example: classic over 4A 55 93 E5 = 0xE6 (spec worked example) */
    uint8_t d[] = {0x4A, 0x55, 0x93, 0xE5};
    CHECK(lin_checksum(0, d, 4, false) == 0xE6);
    /* A frame with a correct checksum sums (with carry) to 0xFF */
    uint8_t pid = lin_protected_id(0x0A);
    uint8_t frame[3] = {0x12, 0xF0};
    frame[2] = lin_checksum(pid, frame, 2, true);
    unsigned sum = pid;
    for (int i = 0; i < 3; i++) { sum += frame[i]; if (sum > 0xFF) sum -= 0xFF; }
    CHECK(sum == 0xFF);
}

/* ------------------------------------------------------- Pi commands */
static void test_host_proto(void)
{
    climate_settings_t s = {0};
    char err[40];
    CHECK(host_parse_line("HOLD", &s, err, sizeof err) == CMD_HOLD);
    CHECK(host_parse_line("SET FAN 5", &s, err, sizeof err) == CMD_SET && s.fan == 5);
    CHECK(host_parse_line("SET BLEND 100", &s, err, sizeof err) == CMD_SET && s.blend == 100);
    CHECK(host_parse_line("SET MODE feet_defrost", &s, err, sizeof err) == CMD_SET && s.mode == VENT_FEET_DEFROST);
    CHECK(host_parse_line("SET AC 1", &s, err, sizeof err) == CMD_SET && s.ac);
    CHECK(host_parse_line("SET RDEF 1\r\n", &s, err, sizeof err) == CMD_SET && s.rear_defrost);
    CHECK(host_parse_line("HB", &s, err, sizeof err) == CMD_HEARTBEAT);
    CHECK(host_parse_line("SHUTDOWN", &s, err, sizeof err) == CMD_SHUTDOWN);
    CHECK(host_parse_line("MODE RUN", &s, err, sizeof err) == CMD_MODE_RUN);
    CHECK(host_parse_line("", &s, err, sizeof err) == CMD_NONE);

    /* Bad input is refused and leaves the settings alone */
    CHECK(host_parse_line("SET FAN 8", &s, err, sizeof err) == CMD_ERROR && s.fan == 5);
    CHECK(host_parse_line("SET FAN 3x", &s, err, sizeof err) == CMD_ERROR && s.fan == 5);
    CHECK(host_parse_line("SET MODE sideways", &s, err, sizeof err) == CMD_ERROR);
    CHECK(host_parse_line("SET AC 2", &s, err, sizeof err) == CMD_ERROR);
    CHECK(host_parse_line("FLY", &s, err, sizeof err) == CMD_ERROR);

    /* STATUS line uses the exact words the Pi's parser expects */
    board_inputs_t in = {.cabin_f = 72.44f, .humidity_pct = 41, .vent_f = 55.1f, .acc = true, .lin_ok = true,
                         .door = true, .board_c = 48.6f};
    char line[240];
    host_format_status(line, sizeof line, &s, &in);
    CHECK(strstr(line, "STATUS fan=5 blend=100 mode=feet_defrost ac=1") == line);
    CHECK(strstr(line, "cabin=72.4") != NULL);
    CHECK(strstr(line, "acc=1 rev=0 lights=0 dim=0 bypass=0 lin=ok") != NULL);
    /* No trailer inputs in this build: no "trl=" at all */
    CHECK(strstr(line, "trl=") == NULL);
    /* With them: running lights on, left flashing, right off, on the end */
    snprintf(in.trailer, sizeof in.trailer, "1F0");
    host_format_status(line, sizeof line, &s, &in);
    CHECK(strstr(line, "lin=ok door=1 tc=49 trl=1F0") != NULL);
}

/* --------------------------------------------------- trailer light check */
/* A square wave: high for on_ms out of every period_ms.
   period_ms 0 = a steady level (high if on_ms isn't 0). */
static bool wave(uint32_t t_rel, uint32_t period_ms, uint32_t on_ms)
{
    if (period_ms == 0) return on_ms != 0;
    return (t_rel % period_ms) < on_ms;
}

/* Feed a wave into a wire for dur_ms from time t0, read every TRL_SAMPLE_MS
   like main.c does. Returns how many reads after the first settle_ms did
   NOT come out as `want` (0 = it behaved). */
static int feed_wave(trl_channel_t *ch, uint32_t t0, uint32_t dur_ms, uint32_t period_ms, uint32_t on_ms,
                     uint32_t settle_ms, trl_state_t want)
{
    int wrong = 0;
    for (uint32_t dt = 0; dt < dur_ms; dt += TRL_SAMPLE_MS) {
        trl_state_t s = trl_update(ch, wave(dt, period_ms, on_ms), t0 + dt);
        if (dt >= settle_ms && s != want) wrong++;
    }
    return wrong;
}

static void test_trailer(void)
{
    trl_channel_t ch;

    /* Nothing on the wire: off */
    trl_init(&ch);
    CHECK(feed_wave(&ch, 0, 2000, 0, 0, 0, TRL_OFF) == 0);

    /* A steady lamp (running lights, or the brake): "on", but only after TRL_STEADY_MS (0.8 s) */
    trl_init(&ch);
    CHECK(feed_wave(&ch, 0, TRL_STEADY_MS - 5, 0, 1, 0, TRL_OFF) == 0);
    trl_init(&ch);
    CHECK(feed_wave(&ch, 0, 3000, 0, 1, TRL_STEADY_MS, TRL_ON) == 0);

    /* Turn signal at 60, 90 and 120 flashes a minute, lit half of each flash
       or (a slow flasher) three quarters of it: never "on" during the first
       flash, "flashing" from the second flash on */
    const uint32_t periods[] = {1000, 667, 500};
    for (int i = 0; i < 3; i++) {
        for (uint32_t quarters = 2; quarters <= 3; quarters++) {
            uint32_t p = periods[i], lit = p * quarters / 4;
            trl_init(&ch);
            int on_during_first = 0;
            for (uint32_t dt = 0; dt < p; dt += TRL_SAMPLE_MS) {
                if (trl_update(&ch, wave(dt, p, lit), dt) == TRL_ON) on_during_first++;
            }
            CHECK(on_during_first == 0);
            trl_init(&ch);
            CHECK(feed_wave(&ch, 0, 10000, p, lit, p + TRL_SAMPLE_MS * 2, TRL_FLASHING) == 0);
        }
    }

    /* Signal cancelled: "flashing" lasts until 1.2 s after the last flash
       (flashes started at 0, 667 ... 2668 ms), then off */
    trl_init(&ch);
    feed_wave(&ch, 0, 3000, 667, 333, 0, TRL_FLASHING);
    CHECK(feed_wave(&ch, 3000, 800, 0, 0, 0, TRL_FLASHING) == 0);      /* 3.0-3.8 s */
    CHECK(feed_wave(&ch, 3800, 1000, 0, 0, 100, TRL_OFF) == 0);        /* 3.9 s on  */

    /* Brake held straight after a turn: flashing at first, then steadily on */
    trl_init(&ch);
    feed_wave(&ch, 0, 2000, 667, 333, 0, TRL_FLASHING);
    CHECK(feed_wave(&ch, 2000, 3000, 0, 1, 1300, TRL_ON) == 0);

    /* A lamp feed pulsed fast to dim it (100 Hz, 30 % on) reads as on, not flashing */
    trl_init(&ch);
    CHECK(feed_wave(&ch, 0, 3000, 10, 3, TRL_STEADY_MS + 10, TRL_ON) == 0);

    /* A 0.3 s blip (a dab of the brake) is neither on nor flashing */
    trl_init(&ch);
    CHECK(feed_wave(&ch, 0, 300, 0, 1, 0, TRL_OFF) == 0);
    CHECK(feed_wave(&ch, 300, 3000, 0, 0, 0, TRL_OFF) == 0);

    /* The millisecond counter wrapping round (every 49 days) changes nothing */
    trl_init(&ch);
    CHECK(feed_wave(&ch, 0xFFFFF000u, 8000, 667, 333, 680, TRL_FLASHING) == 0);

    /* The letters in the STATUS line */
    CHECK(trl_state_char(TRL_OFF) == '0' && trl_state_char(TRL_ON) == '1' && trl_state_char(TRL_FLASHING) == 'F');
}

/* --------------------------------------------------------- button presses */
static void test_presses(void)
{
    press_state_t p;
    press_init(&p);
    climate_settings_t want = {.fan = 3, .blend = 40, .mode = VENT_FACE, .ac = true};
    climate_settings_t rep = {.fan = 3, .blend = 40, .mode = VENT_FACE, .ac = false};
    uint8_t out[8];

    /* A/C differs: the A/C button is held for PRESS_FRAMES frames... */
    for (int i = 0; i < PRESS_FRAMES; i++) {
        build_panel_reply(&p, &want, &rep, out);
        CHECK(out[2] == BTN_AC);
        CHECK(out[0] == 3 && out[1] == 40);  /* knobs always reported */
    }
    /* ...then released, and NOT pressed again during the cooldown even
       though the amp hasn't reported the change yet (no double toggle) */
    for (int i = 0; i < COOLDOWN_FRAMES; i++) {
        build_panel_reply(&p, &want, &rep, out);
        CHECK(out[2] == 0);
    }
    /* Amp now reports A/C on: nothing more to press */
    rep.ac = true;
    build_panel_reply(&p, &want, &rep, out);
    CHECK(out[2] == 0 && out[3] == 0);

    /* Mode change presses that mode's button */
    want.mode = VENT_FEET;
    build_panel_reply(&p, &want, &rep, out);
    CHECK(out[3] == (1u << VENT_FEET));

    /* Real panel: turning its fan knob changes what we want */
    panel_input_t panel = {.present = true, .fan_knob = 3, .temp_knob = 40, .mode_button = -1};
    merge_real_panel(&want, &p, &panel, &rep);
    panel.fan_knob = 6;
    merge_real_panel(&want, &p, &panel, &rep);
    CHECK(want.fan == 6);
    /* Pressing its recirc button flips recirc */
    panel.buttons = BTN_RECIRC;
    merge_real_panel(&want, &p, &panel, &rep);
    CHECK(want.recirc == !rep.recirc);

    /* Amp status encode/decode round trip */
    uint8_t frame[8];
    climate_settings_t a = {.fan = 7, .blend = 0, .mode = VENT_DEFROST, .ac = true, .rear_defrost = true}, b;
    encode_amp_status(&a, frame);
    CHECK(decode_amp_status(frame, &b) && b.fan == 7 && b.mode == VENT_DEFROST && b.ac && b.rear_defrost && !b.recirc);
    frame[0] = 9;  /* impossible fan speed is rejected */
    CHECK(!decode_amp_status(frame, &b));
}

/* ------------------------------------------------------ power / shutdown */
static power_outputs_t step(power_machine_t *m, bool acc, bool halted, uint32_t t)
{
    power_inputs_t in = {.acc = acc, .pi_halted = halted};
    return power_step(m, &in, t);
}

static void test_power(void)
{
    power_machine_t m;
    power_outputs_t o;
    const power_inputs_t on = {.acc = true, .pi_halted = false};

    /* Normal: key off -> amp off at once -> Pi halts -> settle -> everything off */
    power_init(&m, &on, false, 0);
    o = step(&m, true, false, 10);
    CHECK(o.amp_on && o.cam_en && !o.pi_off && o.latch_hold && !o.shutdown_req);
    o = step(&m, false, false, 1000);
    CHECK(m.state == PWR_KEY_OFF && !o.amp_on && !o.pi_off && o.latch_hold);
    o = step(&m, false, true, 31000);                 /* Pi finished its countdown + shutdown */
    CHECK(m.state == PWR_HALTED && !o.pi_off);
    o = step(&m, false, true, 31000 + PI_HALT_SETTLE_MS);
    CHECK(m.state == PWR_OFF && o.pi_off && !o.latch_hold);

    /* Quick stop: key back on before the Pi halts -> nothing lost */
    power_init(&m, &on, false, 0);
    step(&m, false, false, 100);
    o = step(&m, true, false, 5000);
    CHECK(m.state == PWR_RUNNING && o.amp_on);

    /* Backstop: the Pi never shuts down by itself -> we ask it */
    power_init(&m, &on, false, 0);
    step(&m, false, false, 0);
    o = step(&m, false, false, PI_SELF_SHUTDOWN_MS);
    CHECK(m.state == PWR_REQUESTED && o.shutdown_req);
    /* ...and if it still never halts, we cut anyway */
    step(&m, false, false, PI_SELF_SHUTDOWN_MS + PI_HALT_TIMEOUT_MS);
    CHECK(m.state == PWR_HALTED);

    /* Key back on AFTER the Pi halted -> power-cycle it so it boots again */
    power_init(&m, &on, false, 0);
    step(&m, false, false, 0);
    step(&m, false, true, 30000);
    o = step(&m, true, true, 30000 + PI_HALT_SETTLE_MS);
    CHECK(m.state == PWR_RESTARTING && o.pi_off && o.latch_hold);
    o = step(&m, true, false, 30000 + PI_HALT_SETTLE_MS + PI_RESTART_OFF_MS);
    CHECK(m.state == PWR_RUNNING && !o.pi_off && o.amp_on);

    /* Key back on while the Pi is part-way through shutting down: it halts with
       the key ON, and must be power-cycled (the screen used to stay dead ~2 min) */
    power_init(&m, &on, false, 0);
    step(&m, false, false, 0);
    step(&m, true, false, 33000);                     /* key on, the Pi already going down */
    CHECK(m.state == PWR_RUNNING);
    step(&m, true, true, 36000);                      /* a short blip on the pin is ignored */
    step(&m, true, false, 36500);
    step(&m, true, true, 37000);
    step(&m, true, true, 37000 + PI_HALTED_RUNNING_MS - 1);
    CHECK(m.state == PWR_RUNNING);
    uint32_t halted_at = 37000 + PI_HALTED_RUNNING_MS;
    step(&m, true, true, halted_at);
    CHECK(m.state == PWR_HALTED);
    o = step(&m, true, true, halted_at + PI_HALT_SETTLE_MS);
    CHECK(m.state == PWR_RESTARTING && o.pi_off);
    o = step(&m, true, false, halted_at + PI_HALT_SETTLE_MS + PI_RESTART_OFF_MS);
    CHECK(m.state == PWR_RUNNING && !o.pi_off);

    /* Pico reset with the key off: straight into the key-off wait, not "running" */
    power_inputs_t off = {.acc = false, .pi_halted = false};
    power_init(&m, &off, false, 5000);
    CHECK(m.state == PWR_KEY_OFF);
    o = step(&m, false, false, 5000);
    CHECK(!o.amp_on && o.latch_hold);
    step(&m, false, false, 5000 + PI_SELF_SHUTDOWN_MS);
    CHECK(m.state == PWR_REQUESTED);            /* key-off timer started at the reset */
    /* Pico reset after the Pi already halted: settle, then cut */
    off.pi_halted = true;
    power_init(&m, &off, false, 0);
    step(&m, false, true, PI_HALT_SETTLE_MS);
    CHECK(m.state == PWR_OFF);

    /* HOLD (drive report "Keep showing"): each one restarts the 60 s timer... */
    power_init(&m, &on, false, 0);
    step(&m, false, false, 1000);                     /* key off at 1 s */
    CHECK(power_hold(&m, 50000));
    step(&m, false, false, 50000 + PI_SELF_SHUTDOWN_MS - 1);
    CHECK(m.state == PWR_KEY_OFF);                   /* would have been REQUESTED without the hold */
    /* ...but never past 15 minutes after key off */
    CHECK(power_hold(&m, 1000 + MAX_KEY_OFF_HOLD_MS - 1));
    CHECK(!power_hold(&m, 1000 + MAX_KEY_OFF_HOLD_MS));
    step(&m, false, false, 1000 + MAX_KEY_OFF_HOLD_MS - 1 + PI_SELF_SHUTDOWN_MS);
    CHECK(m.state == PWR_REQUESTED);
    /* HOLD does nothing with the key on */
    power_init(&m, &on, false, 0);
    CHECK(!power_hold(&m, 10));

    /* Timer wrap-around after 49 days doesn't break the timing */
    power_init(&m, &on, false, 0xFFFFF000u);
    step(&m, false, false, 0xFFFFF000u);
    step(&m, false, false, 0xFFFFF000u + 1000);       /* wraps past zero */
    CHECK(m.state == PWR_KEY_OFF);
}

/* ---------------------------------- parked sleep, door wake, heat, frozen Pi */
static power_outputs_t step_in(power_machine_t *m, power_inputs_t in, uint32_t t)
{
    return power_step(m, &in, t);
}

static void test_power_parked(void)
{
    power_machine_t m;
    power_outputs_t o;
    power_inputs_t off = {.door_wake_ok = true}, on = {.acc = true, .door_wake_ok = true};

    /* Parked: sleep only after PWR_OFF has lasted PARK_SLEEP_DELAY_MS */
    power_init(&m, &off, true, 1000);
    CHECK(m.state == PWR_OFF);
    CHECK(!power_should_sleep(&m, &off, 1000 + PARK_SLEEP_DELAY_MS - 1));
    CHECK(power_should_sleep(&m, &off, 1000 + PARK_SLEEP_DELAY_MS));
    /* Woken by the key while parked: start the Pi straight away (it is already off) */
    power_init(&m, &on, true, 0);
    o = step_in(&m, on, 1);
    CHECK(m.state == PWR_RUNNING && !o.pi_off && o.amp_on);
    /* A reset while parked never switches the Pi on (old behaviour did) */
    power_init(&m, &off, true, 0);
    o = step_in(&m, off, 1);
    CHECK(m.state == PWR_OFF && o.pi_off && !o.latch_hold);

    /* Door wake: woken by the door -> Pi on, amp off, holds its own power */
    power_inputs_t door = off;
    door.door_opened = true;
    power_init(&m, &door, true, 0);
    o = step_in(&m, off, 10);
    CHECK(m.state == PWR_DOOR_WAIT && !o.pi_off && !o.amp_on && o.latch_hold);
    /* ...key turns: carry on as normal */
    o = step_in(&m, on, 20000);
    CHECK(m.state == PWR_RUNNING && o.amp_on);
    /* ...or nobody drives: normal key-off shutdown after DOOR_WAKE_MS */
    power_init(&m, &door, true, 0);
    step_in(&m, off, DOOR_WAKE_MS - 1);
    CHECK(m.state == PWR_DOOR_WAIT);
    step_in(&m, off, DOOR_WAKE_MS);
    CHECK(m.state == PWR_KEY_OFF);
    /* Door opened while in PWR_OFF (not asleep yet) also wakes */
    power_init(&m, &off, true, 0);
    step_in(&m, door, 5);
    CHECK(m.state == PWR_DOOR_WAIT);
    /* No door wakes left, or too hot: stay parked */
    door.door_wake_ok = false;
    power_init(&m, &door, true, 0);
    CHECK(m.state == PWR_OFF);
    door.door_wake_ok = true;
    door.too_hot = true;
    power_init(&m, &door, true, 0);
    CHECK(m.state == PWR_OFF);

    /* Heat-safe start: key on while hot -> Pi held off */
    power_inputs_t hot = on;
    hot.too_hot = true;
    power_init(&m, &hot, true, 0);
    o = step_in(&m, hot, 10);
    CHECK(m.state == PWR_HEAT_WAIT && o.pi_off && !o.amp_on && o.latch_hold);
    /* ...cools down -> start */
    o = step_in(&m, on, 60000);
    CHECK(m.state == PWR_RUNNING && !o.pi_off);
    /* ...reverse gear starts it at once (backup camera) */
    power_init(&m, &hot, true, 0);
    power_inputs_t hot_rev = hot;
    hot_rev.reverse = true;
    step_in(&m, hot_rev, 10);
    CHECK(m.state == PWR_RUNNING);
    /* ...never waits longer than HEAT_MAX_WAIT_MS */
    power_init(&m, &hot, true, 0);
    step_in(&m, hot, HEAT_MAX_WAIT_MS - 1);
    CHECK(m.state == PWR_HEAT_WAIT);
    step_in(&m, hot, HEAT_MAX_WAIT_MS);
    CHECK(m.state == PWR_RUNNING);
    /* ...key off while waiting -> parked again */
    power_init(&m, &hot, true, 0);
    step_in(&m, (power_inputs_t){.too_hot = true}, 100);
    CHECK(m.state == PWR_OFF);
    /* Heat applies after a key-off/key-on restart too */
    power_init(&m, &off, true, 0);
    step_in(&m, hot, 10);
    CHECK(m.state == PWR_RESTARTING);
    step_in(&m, hot, 10 + PI_RESTART_OFF_MS);
    CHECK(m.state == PWR_HEAT_WAIT);
    /* A Pico reset with the key on while the Pi runs is NOT held for heat */
    power_init(&m, &hot, false, 0);
    CHECK(m.state == PWR_RUNNING);

    /* Frozen Pi while driving: power-cycle it, then run again */
    power_init(&m, &on, false, 0);
    power_inputs_t frozen = on;
    frozen.pi_frozen = true;
    o = step_in(&m, frozen, 1000);
    CHECK(m.state == PWR_RESTARTING && o.pi_off);
    o = step_in(&m, on, 1000 + PI_RESTART_OFF_MS);
    CHECK(m.state == PWR_RUNNING && !o.pi_off);
    CHECK(strcmp(power_state_name(PWR_DOOR_WAIT), "door_wait") == 0);
    CHECK(strcmp(power_state_name(PWR_HEAT_WAIT), "heat_wait") == 0);
}

/* ------------------------------------------------- steering-wheel buttons */
static void test_swc(void)
{
    swc_channel_t ch;
    int v = 0;
    swc_init(&ch);
    /* Idle reading: reported once it has settled for SWC_STABLE_SAMPLES */
    CHECK(!swc_update(&ch, 4000, &v));
    CHECK(!swc_update(&ch, 4010, &v));
    CHECK(swc_update(&ch, 3995, &v) && v == 3995);
    CHECK(!swc_update(&ch, 4001, &v));            /* same again: nothing new */
    /* Bouncing button: no report until it settles */
    CHECK(!swc_update(&ch, 2500, &v));
    CHECK(!swc_update(&ch, 1200, &v));
    CHECK(!swc_update(&ch, 1210, &v));
    CHECK(swc_update(&ch, 1205, &v) && v == 1205);
    /* Small drift (heat, voltage) is not a new press */
    for (int i = 0; i < 5; i++) CHECK(!swc_update(&ch, 1205 + 60, &v));
    /* Release: back to idle is reported */
    swc_update(&ch, 4000, &v);
    swc_update(&ch, 4000, &v);
    CHECK(swc_update(&ch, 4000, &v) && v == 4000);
}

int main(void)
{
    test_lin();
    test_host_proto();
    test_presses();
    test_power();
    test_trailer();
    test_power_parked();
    test_swc();
    printf("%d checks, %d failed\n", checks, failures);
    return failures ? 1 : 0;
}
