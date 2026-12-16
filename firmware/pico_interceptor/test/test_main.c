/*
 * Host unit tests for the firmware's pure-logic files. These run on a
 * normal PC (no Pico needed):   make -C firmware/pico_interceptor/test
 *
 * Covers: LIN parity/checksum, the Pi command parser, the STATUS line,
 * button-press logic, and the power/shutdown state machine.
 */
#include <stdio.h>
#include <string.h>

#include "../src/climate_map.h"
#include "../src/config.h"
#include "../src/host_proto.h"
#include "../src/lin_frame.h"
#include "../src/power_logic.h"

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
    board_inputs_t in = {.cabin_f = 72.44f, .humidity_pct = 41, .vent_f = 55.1f, .acc = true, .lin_ok = true};
    char line[200];
    host_format_status(line, sizeof line, &s, &in);
    CHECK(strstr(line, "STATUS fan=5 blend=100 mode=feet_defrost ac=1") == line);
    CHECK(strstr(line, "cabin=72.4") != NULL);
    CHECK(strstr(line, "acc=1 rev=0 lights=0 dim=0 bypass=0 lin=ok") != NULL);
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
    power_init(&m, &on, 0);
    o = step(&m, true, false, 10);
    CHECK(o.amp_on && o.cam_en && !o.pi_off && o.latch_hold && !o.shutdown_req);
    o = step(&m, false, false, 1000);
    CHECK(m.state == PWR_KEY_OFF && !o.amp_on && !o.pi_off && o.latch_hold);
    o = step(&m, false, true, 31000);                 /* Pi finished its countdown + shutdown */
    CHECK(m.state == PWR_HALTED && !o.pi_off);
    o = step(&m, false, true, 31000 + PI_HALT_SETTLE_MS);
    CHECK(m.state == PWR_OFF && o.pi_off && !o.latch_hold);

    /* Quick stop: key back on before the Pi halts -> nothing lost */
    power_init(&m, &on, 0);
    step(&m, false, false, 100);
    o = step(&m, true, false, 5000);
    CHECK(m.state == PWR_RUNNING && o.amp_on);

    /* Backstop: the Pi never shuts down by itself -> we ask it */
    power_init(&m, &on, 0);
    step(&m, false, false, 0);
    o = step(&m, false, false, PI_SELF_SHUTDOWN_MS);
    CHECK(m.state == PWR_REQUESTED && o.shutdown_req);
    /* ...and if it still never halts, we cut anyway */
    step(&m, false, false, PI_SELF_SHUTDOWN_MS + PI_HALT_TIMEOUT_MS);
    CHECK(m.state == PWR_HALTED);

    /* Key back on AFTER the Pi halted -> power-cycle it so it boots again */
    power_init(&m, &on, 0);
    step(&m, false, false, 0);
    step(&m, false, true, 30000);
    o = step(&m, true, true, 30000 + PI_HALT_SETTLE_MS);
    CHECK(m.state == PWR_RESTARTING && o.pi_off && o.latch_hold);
    o = step(&m, true, false, 30000 + PI_HALT_SETTLE_MS + PI_RESTART_OFF_MS);
    CHECK(m.state == PWR_RUNNING && !o.pi_off && o.amp_on);

    /* Pico reset with the key off: straight into the key-off wait, not "running" */
    power_inputs_t off = {.acc = false, .pi_halted = false};
    power_init(&m, &off, 5000);
    CHECK(m.state == PWR_KEY_OFF);
    o = step(&m, false, false, 5000);
    CHECK(!o.amp_on && o.latch_hold);
    step(&m, false, false, 5000 + PI_SELF_SHUTDOWN_MS);
    CHECK(m.state == PWR_REQUESTED);            /* key-off timer started at the reset */
    /* Pico reset after the Pi already halted: settle, then cut */
    off.pi_halted = true;
    power_init(&m, &off, 0);
    step(&m, false, true, PI_HALT_SETTLE_MS);
    CHECK(m.state == PWR_OFF);

    /* HOLD (drive report "Keep showing"): each one restarts the 60 s timer... */
    power_init(&m, &on, 0);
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
    power_init(&m, &on, 0);
    CHECK(!power_hold(&m, 10));

    /* Timer wrap-around after 49 days doesn't break the timing */
    power_init(&m, &on, 0xFFFFF000u);
    step(&m, false, false, 0xFFFFF000u);
    step(&m, false, false, 0xFFFFF000u + 1000);       /* wraps past zero */
    CHECK(m.state == PWR_KEY_OFF);
}

int main(void)
{
    test_lin();
    test_host_proto();
    test_presses();
    test_power();
    printf("%d checks, %d failed\n", checks, failures);
    return failures ? 1 : 0;
}
