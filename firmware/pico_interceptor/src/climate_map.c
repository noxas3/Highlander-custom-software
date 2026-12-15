/*
 * climate_map.c - see climate_map.h.
 *
 * PLACEHOLDER BYTE LAYOUT (replace after sniffing Hamish):
 *
 *   Panel reply (panel -> amp), 8 bytes:
 *     [0] fan knob 0..7
 *     [1] temperature knob 0..100
 *     [2] buttons: bit0 A/C, bit1 RECIRC, bit2 REAR DEFROST, bit3 REAR
 *     [3] mode buttons: bit n = vent mode n held (face, bilevel, feet, feet+def, defrost)
 *     [4..7] unused (0)
 *
 *   Amp status (amp -> panel), 8 bytes:
 *     [0] fan 0..7   [1] blend 0..100   [2] bits: A/C, RECIRC, RDEF, REAR   [3] vent mode 0..4
 */
#include "climate_map.h"

#include <string.h>

void press_init(press_state_t *p)
{
    memset(p, 0, sizeof *p);
    p->pressing_mode = -1;
    p->last_panel.mode_button = -1;
}

/* Which BTN_* bits are "on" in a settings struct */
static uint8_t toggles_of(const climate_settings_t *s)
{
    return (uint8_t)((s->ac ? BTN_AC : 0) | (s->recirc ? BTN_RECIRC : 0) |
                     (s->rear_defrost ? BTN_RDEF : 0) | (s->rear ? BTN_REAR : 0));
}

void merge_real_panel(climate_settings_t *want, press_state_t *p, const panel_input_t *panel,
                      const climate_settings_t *reported)
{
    const panel_input_t *old = &p->last_panel;
    if (panel->present && old->present) {
        /* A knob moved -> the driver turned it -> that's what they want now */
        if (panel->fan_knob != old->fan_knob) want->fan = panel->fan_knob;
        if (panel->temp_knob != old->temp_knob) want->blend = panel->temp_knob;

        /* A button was just pressed down -> it will toggle that function,
           so the wanted value becomes the opposite of the current one */
        uint8_t newly = (uint8_t)(panel->buttons & ~old->buttons);
        if (newly & BTN_AC) want->ac = !reported->ac;
        if (newly & BTN_RECIRC) want->recirc = !reported->recirc;
        if (newly & BTN_RDEF) want->rear_defrost = !reported->rear_defrost;
        if (newly & BTN_REAR) want->rear = !reported->rear;
        if (panel->mode_button >= 0 && panel->mode_button != old->mode_button) {
            want->mode = (vent_mode_t)panel->mode_button;
        }
    }
    p->last_panel = *panel;
}

void build_panel_reply(press_state_t *p, const climate_settings_t *want,
                       const climate_settings_t *reported, uint8_t out[8])
{
    memset(out, 0, 8);

    /* Knobs: just report the wanted position */
    out[0] = want->fan;
    out[1] = want->blend;

    if (p->frames_left > 0) {
        /* Still holding a button down */
        p->frames_left--;
        if (p->frames_left == 0) p->cooldown = COOLDOWN_FRAMES;
    } else if (p->cooldown > 0) {
        /* Released; give the amp time to react before deciding again */
        p->cooldown--;
        p->pressing = 0;
        p->pressing_mode = -1;
    } else {
        /* Decide what (if anything) needs pressing */
        p->pressing = (uint8_t)(toggles_of(want) ^ toggles_of(reported)); /* every toggle that differs */
        p->pressing_mode = (want->mode != reported->mode) ? (int8_t)want->mode : -1;
        if (p->pressing || p->pressing_mode >= 0) p->frames_left = PRESS_FRAMES;
    }

    if (p->frames_left > 0) {
        out[2] = p->pressing;
        if (p->pressing_mode >= 0) out[3] = (uint8_t)(1u << p->pressing_mode);
    }
}

bool decode_amp_status(const uint8_t d[8], climate_settings_t *r)
{
    if (d[0] > 7 || d[1] > 100 || d[3] >= VENT_COUNT) return false;  /* sanity check */
    r->fan = d[0];
    r->blend = d[1];
    r->ac = d[2] & BTN_AC;
    r->recirc = d[2] & BTN_RECIRC;
    r->rear_defrost = d[2] & BTN_RDEF;
    r->rear = d[2] & BTN_REAR;
    r->mode = (vent_mode_t)d[3];
    return true;
}

void encode_amp_status(const climate_settings_t *s, uint8_t out[8])
{
    memset(out, 0, 8);
    out[0] = s->fan;
    out[1] = s->blend;
    out[2] = toggles_of(s);
    out[3] = (uint8_t)s->mode;
}

bool decode_panel_reply(const uint8_t d[8], panel_input_t *panel)
{
    if (d[0] > 7 || d[1] > 100) return false;
    panel->present = true;
    panel->fan_knob = d[0];
    panel->temp_knob = d[1];
    panel->buttons = d[2] & 0x0F;
    panel->mode_button = -1;
    for (int i = 0; i < VENT_COUNT; i++) {
        if (d[3] & (1u << i)) {
            panel->mode_button = (int8_t)i;
            break;
        }
    }
    return true;
}
