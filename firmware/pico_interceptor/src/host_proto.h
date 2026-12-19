/*
 * host_proto.h - the text commands from the Pi, and the STATUS line back.
 *
 * Exactly the same language as hamish/climate/protocol.py on the Pi:
 *
 *   SET FAN 0..7 | SET BLEND 0..100 | SET MODE face|bilevel|feet|feet_defrost|defrost
 *   SET AC 0|1 | SET RECIRC 0|1 | SET RDEF 0|1 | SET REAR 0|1
 *   HB         (heartbeat)
 *   SHUTDOWN   (Pi is powering off)
 *   MODE SNIFF | MODE RUN   (sniff = print every LIN frame, send nothing on LIN)
 *
 *   (the reply to these is always on its own line; unsolicited lines are
 *    STATUS, EVENT and "SWC <wire> <reading>" for the wheel buttons)
 *
 * STATUS also carries door= (driver's door open, firmware with door wake)
 * and tc= (the box temperature in deg C, from the Pico's own sensor).
 * The STATUS line back ends with "trl=..." when the firmware has the
 * trailer light check (ENABLE_TRAILER): running lights, left, right, each
 * 0 = off, 1 = on, F = flashing (see trailer.h).
 *
 * Pure C with no Pico calls, so it's tested on a PC (see ../test).
 */
#ifndef HAMISH_HOST_PROTO_H
#define HAMISH_HOST_PROTO_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

/* Vent modes, in the same order as the Pi's list */
typedef enum { VENT_FACE = 0, VENT_BILEVEL, VENT_FEET, VENT_FEET_DEFROST, VENT_DEFROST, VENT_COUNT } vent_mode_t;

/* Everything the climate system can be set to */
typedef struct {
    uint8_t fan;          /* 0 = off .. 7 */
    uint8_t blend;        /* 0 = full cold .. 100 = full hot */
    vent_mode_t mode;
    bool ac;
    bool recirc;
    bool rear_defrost;
    bool rear;            /* REAR blower button */
} climate_settings_t;

/* What a command line asked for */
typedef enum {
    CMD_NONE = 0,     /* blank line */
    CMD_SET,          /* a setting was changed (already applied to the settings struct) */
    CMD_HEARTBEAT,
    CMD_SHUTDOWN,
    CMD_HOLD,         /* key is off but the driver is reading the screen: stay on a bit longer */
    CMD_MODE_SNIFF,
    CMD_MODE_RUN,
    CMD_ERROR         /* bad command; error text is filled in */
} host_cmd_t;

/*
 * Parse one line from the Pi. For SET commands the change is written into
 * *settings. On CMD_ERROR a short reason is written into err (size err_len).
 */
host_cmd_t host_parse_line(const char *line, climate_settings_t *settings, char *err, size_t err_len);

/* Name of a vent mode as used on the wire ("face", "feet"...) */
const char *vent_mode_name(vent_mode_t mode);

/* Sensor and input readings that go into the STATUS line */
typedef struct {
    float cabin_f;
    float humidity_pct;
    float vent_f;
    bool acc;
    bool reverse;
    bool lights;      /* headlights / parking lights on (radio plug ILL+) */
    int dim_pct;      /* dash dimmer: % of the time the dash lamps are lit (100 = brightest) */
    bool bypass;      /* relay is in bypass (factory panel in control) */
    bool lin_ok;      /* we heard the A/C amplifier recently */
    bool door;        /* driver's door open */
    float board_c;    /* box temperature behind the dash (Pico chip sensor), deg C */
    char trailer[4];  /* trailer plug: running lights, left, right as '0' / '1' / 'F' (trailer.h);
                         empty string = this firmware has no trailer inputs, so no "trl=" */
} board_inputs_t;

/* Build "STATUS fan=3 blend=55 ..." into out. Returns number of chars written. */
int host_format_status(char *out, size_t out_len, const climate_settings_t *reported, const board_inputs_t *in);

#endif
