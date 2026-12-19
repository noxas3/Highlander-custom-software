/*
 * host_proto.c - parse the Pi's commands and format STATUS lines.
 */
#include "host_proto.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static const char *const VENT_NAMES[VENT_COUNT] = {"face", "bilevel", "feet", "feet_defrost", "defrost"};

const char *vent_mode_name(vent_mode_t mode)
{
    return (mode < VENT_COUNT) ? VENT_NAMES[mode] : "face";
}

/* Copy an error message safely and return CMD_ERROR */
static host_cmd_t fail(char *err, size_t err_len, const char *why)
{
    if (err && err_len) {
        snprintf(err, err_len, "%s", why);
    }
    return CMD_ERROR;
}

/* Read a whole-number value. Returns false if it isn't a clean number in range. */
static bool parse_int(const char *text, long low, long high, long *out)
{
    char *end = NULL;
    long v = strtol(text, &end, 10);
    if (end == text || *end != '\0' || v < low || v > high) {
        return false;
    }
    *out = v;
    return true;
}

host_cmd_t host_parse_line(const char *line, climate_settings_t *s, char *err, size_t err_len)
{
    /* Work on a copy, because strtok changes the string it splits */
    char buf[64];
    snprintf(buf, sizeof buf, "%s", line);

    char *word = strtok(buf, " \t\r\n");
    if (word == NULL) {
        return CMD_NONE;
    }
    if (strcmp(word, "HB") == 0) {
        return CMD_HEARTBEAT;
    }
    if (strcmp(word, "SHUTDOWN") == 0) {
        return CMD_SHUTDOWN;
    }
    if (strcmp(word, "HOLD") == 0) {
        return CMD_HOLD;
    }
    if (strcmp(word, "MODE") == 0) {
        char *which = strtok(NULL, " \t\r\n");
        if (which && strcmp(which, "SNIFF") == 0) return CMD_MODE_SNIFF;
        if (which && strcmp(which, "RUN") == 0) return CMD_MODE_RUN;
        return fail(err, err_len, "MODE needs SNIFF or RUN");
    }
    if (strcmp(word, "SET") != 0) {
        return fail(err, err_len, "unknown command");
    }

    /* SET <NAME> <VALUE> */
    char *name = strtok(NULL, " \t\r\n");
    char *value = strtok(NULL, " \t\r\n");
    if (!name || !value) {
        return fail(err, err_len, "SET needs a name and a value");
    }

    long v;
    if (strcmp(name, "MODE") == 0) {
        for (int i = 0; i < VENT_COUNT; i++) {
            if (strcmp(value, VENT_NAMES[i]) == 0) {
                s->mode = (vent_mode_t)i;
                return CMD_SET;
            }
        }
        return fail(err, err_len, "bad mode");
    }
    if (strcmp(name, "FAN") == 0) {
        if (!parse_int(value, 0, 7, &v)) return fail(err, err_len, "fan must be 0-7");
        s->fan = (uint8_t)v;
        return CMD_SET;
    }
    if (strcmp(name, "BLEND") == 0) {
        if (!parse_int(value, 0, 100, &v)) return fail(err, err_len, "blend must be 0-100");
        s->blend = (uint8_t)v;
        return CMD_SET;
    }

    /* The rest are on/off switches */
    if (!parse_int(value, 0, 1, &v)) {
        return fail(err, err_len, "value must be 0 or 1");
    }
    if (strcmp(name, "AC") == 0)          s->ac = v;
    else if (strcmp(name, "RECIRC") == 0) s->recirc = v;
    else if (strcmp(name, "RDEF") == 0)   s->rear_defrost = v;
    else if (strcmp(name, "REAR") == 0)   s->rear = v;
    else return fail(err, err_len, "unknown setting");
    return CMD_SET;
}

int host_format_status(char *out, size_t out_len, const climate_settings_t *r, const board_inputs_t *in)
{
    /* Temperatures are sent with one decimal: "cabin=72.4" */
    int n = snprintf(out, out_len,
                    "STATUS fan=%u blend=%u mode=%s ac=%d recirc=%d rdef=%d rear=%d "
                    "cabin=%.1f hum=%.0f vent=%.1f acc=%d rev=%d lights=%d dim=%d bypass=%d lin=%s "
                    "door=%d tc=%.0f",
                    r->fan, r->blend, vent_mode_name(r->mode), r->ac, r->recirc, r->rear_defrost, r->rear,
                    (double)in->cabin_f, (double)in->humidity_pct, (double)in->vent_f,
                    in->acc, in->reverse, in->lights, in->dim_pct, in->bypass, in->lin_ok ? "ok" : "lost",
                    in->door, (double)in->board_c);
    /* Trailer plug states on the end, only when this firmware reads them */
    if (in->trailer[0] != '\0' && n >= 0 && (size_t)n < out_len) {
        n += snprintf(out + n, out_len - (size_t)n, " trl=%s", in->trailer);
    }
    return n;
}
