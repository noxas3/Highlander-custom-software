/*
 * sensors.h - reading the board's inputs. All return "real world" values
 * (true = key on, degrees F, volts), with the active-low wiring handled inside.
 */
#ifndef HAMISH_SENSORS_H
#define HAMISH_SENSORS_H

#include <stdbool.h>

void sensors_init(void);
bool acc_raw(void);          /* key in ACC/ON (not debounced)     */
bool reverse_raw(void);      /* reverse gear                      */
bool lights_raw(void);       /* parking lights / headlights on    */
bool defrost_button(void);   /* hidden backup button held          */
bool pi_halted(void);        /* Pi finished shutting down          */
float battery_volts(void);
void sensors_poll_cabin(float *cabin_f, float *humidity_pct);  /* call about once a second */
float sensors_vent_f(void);

#endif
