/*
 * trailer.h - the trailer light check: turns one trailer-plug wire into
 * "off", "on" or "flashing".
 *
 * Hardware (schematic rev F): a plug-in Y-splitter at the trailer's 4-way
 * flat plug brings three wires back to the head unit through opto board U34:
 *   running lights (brown)  -> GP22
 *   left stop/turn (yellow) -> GP4
 *   right stop/turn (green) -> GP5
 * On a 4-way plug the brake and the turn signal share one wire per side, so
 * a side that FLASHES is a turn signal (or the hazards), and a side that is
 * steadily ON is the brake.
 *
 * main.c calls trl_update() for each wire every few milliseconds with the
 * wire's level (true = 12 V at the plug). The result goes to the Pi in the
 * STATUS line as "trl=" plus one letter per wire, running lights first:
 *   0 = off, 1 = steadily on, F = flashing.      e.g. "trl=1F0"
 * The Pi compares that with what the car is doing (hamish/trailer/).
 *
 * Pure C with no Pico calls, so it's unit-tested on a PC (see ../test).
 */
#ifndef HAMISH_TRAILER_H
#define HAMISH_TRAILER_H

#include <stdbool.h>
#include <stdint.h>

typedef enum { TRL_OFF = 0, TRL_ON, TRL_FLASHING } trl_state_t;

/* Everything remembered about one wire. All times are in milliseconds. */
typedef struct {
    bool seen_high;           /* has the wire ever been high? (last_high_ms is valid) */
    uint32_t last_high_ms;    /* last time the wire itself was high */
    bool lit;                 /* smoothed: high at any moment in the last TRL_HOLD_MS */
    int rises;                /* how many times it has lit up (only 0, 1 or 2+ matter) */
    uint32_t last_rise_ms;    /* when it last lit up */
    uint32_t prev_rise_ms;    /* when it lit up the time before that */
    trl_state_t state;        /* the answer: off, on or flashing */
} trl_channel_t;

/* Start a wire off as "off", with nothing seen yet */
void trl_init(trl_channel_t *ch);

/* Feed in the wire's level at time now_ms; returns (and stores) its state */
trl_state_t trl_update(trl_channel_t *ch, bool high, uint32_t now_ms);

/* The STATUS line letter for a state: '0', '1' or 'F' */
char trl_state_char(trl_state_t state);

#endif
