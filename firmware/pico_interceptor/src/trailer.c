/*
 * trailer.c - sort one trailer-plug wire into off / on / flashing.
 * See trailer.h for the wiring and the STATUS letters.
 *
 * How it decides, in order:
 *   1. Smoothing. The wire counts as "lit" while it has been high at any
 *      moment in the last TRL_HOLD_MS (30 ms). A lamp feed that is pulsed
 *      fast to dim it then reads as steadily lit, while a turn signal's
 *      dark gaps (an eighth of a second or more) still show.
 *   2. Flashing. It lit up twice within TRL_FLASH_PERIOD_MS (1.2 s) of each
 *      other, and the latest of those was less than TRL_FLASH_PERIOD_MS ago.
 *      US flashers run at 60 to 120 flashes a minute (one every 0.5 to 1 s),
 *      so a working turn signal always passes, and "flashing" ends about
 *      1.2 s after the last flash.
 *   3. On. Lit, not flashing, and lit for at least TRL_STEADY_MS (0.8 s)
 *      without going dark. That's longer than one turn-signal flash (a slow
 *      flasher can stay lit about 3/4 s), so the first flash of a turn is
 *      never mistaken for the brake.
 *   4. Off. Anything else, including the first 0.8 s of a steady lamp
 *      (it shows as "on" a moment later).
 *
 * Times only ever go into subtractions, so the millisecond counter wrapping
 * round (every 49 days) does no harm.
 */
#include "trailer.h"

#include "config.h"

void trl_init(trl_channel_t *ch)
{
    *ch = (trl_channel_t){.state = TRL_OFF};
}

trl_state_t trl_update(trl_channel_t *ch, bool high, uint32_t now_ms)
{
    /* 1. Smoothing: lit while high now, or high within the last TRL_HOLD_MS */
    if (high) {
        ch->seen_high = true;
        ch->last_high_ms = now_ms;
    }
    bool lit = ch->seen_high && (now_ms - ch->last_high_ms) < TRL_HOLD_MS;

    /* Dark -> lit: a new flash (or a lamp that just came on). Remember when. */
    if (lit && !ch->lit) {
        ch->prev_rise_ms = ch->last_rise_ms;
        ch->last_rise_ms = now_ms;
        if (ch->rises < 2) ch->rises++;
    }
    ch->lit = lit;

    /* 2. Flashing: two rises close together, the latest one recent */
    bool recent = ch->rises >= 1 && (now_ms - ch->last_rise_ms) < TRL_FLASH_PERIOD_MS;
    bool close_pair = ch->rises >= 2 && (ch->last_rise_ms - ch->prev_rise_ms) < TRL_FLASH_PERIOD_MS;

    if (recent && close_pair) {
        ch->state = TRL_FLASHING;
    } else if (lit && (now_ms - ch->last_rise_ms) >= TRL_STEADY_MS) {
        ch->state = TRL_ON;           /* 3. lit long enough without a break */
    } else {
        ch->state = TRL_OFF;          /* 4. dark, or not lit long enough yet */
    }
    return ch->state;
}

char trl_state_char(trl_state_t state)
{
    switch (state) {
    case TRL_ON:       return '1';
    case TRL_FLASHING: return 'F';
    default:           return '0';
    }
}
