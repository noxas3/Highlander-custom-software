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
/* Trailer plug wires (only built with ENABLE_TRAILER): true = 12 V at the plug */
bool trl_tail_raw(void);     /* running lights                    */
bool trl_left_raw(void);     /* left stop/turn                    */
bool trl_right_raw(void);    /* right stop/turn                   */
bool door_open_raw(void);    /* driver's door open (only with ENABLE_DOOR_WAKE) */
float battery_volts(void);
float board_temp_c(void);    /* the Pico's own chip temperature = the box behind the dash, deg C */
int swc_raw(int channel);    /* steering-wheel button wire 1 or 2: raw ADC reading 0-4095 */
/* Dash dimmer: call dim_measure_start(), wait DIM_WINDOW_MS, then
   dim_measure_percent() = % of that time the dash lamps were lit (0-100). */
void dim_measure_start(void);
int dim_measure_percent(void);
void sensors_poll_cabin(float *cabin_f, float *humidity_pct);  /* call about once a second */
float sensors_vent_f(void);

#endif
