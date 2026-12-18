/*
 * swc.h - steering-wheel buttons, the Pico's half.
 *
 * Hamish's wheel buttons are a resistor ladder: each button pulls the wire
 * to a different voltage, read on ADC1 / ADC2. Which reading means which
 * button differs from car to car, so the Pico does NOT decide that. It only
 * waits for a reading to settle (no bounce, no half-pressed values) and
 * tells the Pi when a settled reading has moved:
 *
 *   SWC 1 1873     wire 1 settled at 1873 (out of 4095)
 *
 * The Pi learns which reading is "no button" and which is each button on the
 * Settings > Wheel buttons screen. Pure logic: tested on a PC (../test).
 */
#ifndef HAMISH_SWC_H
#define HAMISH_SWC_H

#include <stdbool.h>
#include <stdint.h>

typedef struct {
    int last;        /* previous raw sample                                     */
    int run;         /* how many samples in a row stayed within SWC_STABLE_COUNTS */
    int reported;    /* last settled value we told the Pi (-1 = nothing yet)    */
} swc_channel_t;

void swc_init(swc_channel_t *ch);

/* Feed one raw 12-bit sample (call every SWC_SAMPLE_MS). Returns true when
   a new settled value should be sent; it is written to *settled. */
bool swc_update(swc_channel_t *ch, int raw, int *settled);

#endif
