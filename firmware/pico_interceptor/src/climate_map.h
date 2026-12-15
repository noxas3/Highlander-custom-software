/*
 * climate_map.h - turning "what the screen wants" into the bytes the
 * A/C amplifier expects from the climate panel, and back.
 *
 * !!! THE BYTE LAYOUT IN climate_map.c IS A PLACEHOLDER GUESS !!!
 * Hamish's real layout must be decoded with sniff mode first (press each
 * button, watch which bit changes). Only the two pack/unpack functions
 * need rewriting once it's known; the logic around them stays the same.
 *
 * Buttons vs knobs:
 *   * Knobs (fan, temperature) are reported by the panel as a position, so
 *     we just report the position we want.
 *   * Buttons (A/C, recirc, rear defrost, REAR, mode buttons) are momentary:
 *     the panel says "A/C button is pressed" and the amplifier toggles A/C.
 *     So to change A/C we "press" the button for a few frames, then wait to
 *     see the amplifier's status change before pressing again (otherwise we
 *     could toggle it twice and end up where we started).
 *
 * Merging with the real panel (while it's still connected as a backup):
 *   if someone turns a real knob or presses a real button, that wins and
 *   becomes the new wanted setting, so the screen follows the panel.
 */
#ifndef HAMISH_CLIMATE_MAP_H
#define HAMISH_CLIMATE_MAP_H

#include <stdbool.h>
#include <stdint.h>

#include "host_proto.h"

/* Button bits we can "press" */
enum {
    BTN_AC = 1u << 0,
    BTN_RECIRC = 1u << 1,
    BTN_RDEF = 1u << 2,
    BTN_REAR = 1u << 3,
};

/* What the real panel is currently doing (decoded from its LIN reply) */
typedef struct {
    bool present;          /* panel answered recently                 */
    uint8_t fan_knob;      /* 0..7                                    */
    uint8_t temp_knob;     /* 0..100                                  */
    uint8_t buttons;       /* BTN_* bits currently held down          */
    int8_t mode_button;    /* -1 = none, else vent_mode_t held down   */
} panel_input_t;

/* Remembers which button we're pressing and for how long */
typedef struct {
    uint8_t pressing;      /* BTN_* bits being held this frame          */
    int8_t pressing_mode;  /* vent mode button being held, -1 = none     */
    uint8_t frames_left;   /* frames to keep holding                     */
    uint8_t cooldown;      /* frames to wait for the amp to react         */
    panel_input_t last_panel;
} press_state_t;

#define PRESS_FRAMES    3   /* hold a button for 3 frames (~150 ms)    */
#define COOLDOWN_FRAMES 10  /* then wait ~0.5 s for the amp to react   */

void press_init(press_state_t *p);

/*
 * Real panel moved? Copy its change into *want (the panel wins).
 * Call each time a new panel reply is decoded.
 */
void merge_real_panel(climate_settings_t *want, press_state_t *p, const panel_input_t *panel,
                      const climate_settings_t *reported);

/*
 * Build our 8-byte "panel" reply for the amplifier.
 * want = what the screen asked for, reported = what the amp last said it's doing.
 */
void build_panel_reply(press_state_t *p, const climate_settings_t *want,
                       const climate_settings_t *reported, uint8_t out[8]);

/* Decode the amp's status frame into "reported" settings. Returns false if it looks wrong. */
bool decode_amp_status(const uint8_t data[8], climate_settings_t *reported);

/* Decode the real panel's reply frame. */
bool decode_panel_reply(const uint8_t data[8], panel_input_t *panel);

/* Build an amp-status frame (we send it to the real panel so its lights match). */
void encode_amp_status(const climate_settings_t *s, uint8_t out[8]);

#endif
