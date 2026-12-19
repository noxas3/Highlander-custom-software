/*
 * swc.c - see swc.h. Waits for a wheel-button reading to settle, then
 * reports it if it moved far enough from the last one we reported.
 */
#include "swc.h"

#include <stdlib.h>

#include "config.h"

void swc_init(swc_channel_t *ch)
{
    ch->last = -1;
    ch->run = 0;
    ch->reported = -1;
}

bool swc_update(swc_channel_t *ch, int raw, int *settled)
{
    /* Count how long the reading has stayed put */
    if (ch->last >= 0 && abs(raw - ch->last) <= SWC_STABLE_COUNTS) ch->run++;
    else ch->run = 1;
    ch->last = raw;

    if (ch->run < SWC_STABLE_SAMPLES) return false;          /* still moving (button bouncing) */
    if (ch->reported >= 0 && abs(raw - ch->reported) < SWC_CHANGE_COUNTS) return false;  /* no real change */

    ch->reported = raw;
    *settled = raw;
    return true;
}
