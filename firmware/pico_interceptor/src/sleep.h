/*
 * sleep.h - the Pico's deep sleep ("dormant") while the car is parked.
 *
 * Awake, the Pico draws about 25 mA, which is the whole of a car's
 * guideline parked-drain budget. Dormant it draws about 0.8 mA: every
 * clock is stopped and only a pin change can wake it.
 *
 * Wake sources: the key (ACC) and, when allowed, the driver's door.
 * Waking restarts the Pico from scratch (a clean reboot), so nothing has
 * to be "un-slept". Notes that must survive the reboot (parked or not, how
 * many door wakes are used up) are kept in the watchdog's scratch
 * registers, which a watchdog reboot leaves alone.
 */
#ifndef HAMISH_SLEEP_H
#define HAMISH_SLEEP_H

#include <stdbool.h>
#include <stdint.h>

/* Remembered across a reboot (but not a power loss) */
typedef struct {
    bool parked;           /* we were parked with the Pi off when we restarted */
    uint32_t door_wakes;   /* door wakes used since the key was last on */
} park_memory_t;

park_memory_t park_memory_load(void);
void park_memory_save(const park_memory_t *mem);

/* Stop everything until the key (or, if door_wake, the door) wakes us,
   then reboot. Never returns. */
void sleep_until_woken(bool door_wake);

#endif
