/*
 * power_logic.c - see power_logic.h for the story this implements.
 */
#include "power_logic.h"

#include "config.h"

/* Switch to a new state and remember when it happened */
static void go(power_machine_t *m, power_state_t s, uint32_t now_ms)
{
    m->state = s;
    m->since_ms = now_ms;
    if (s == PWR_KEY_OFF) m->key_off_ms = now_ms;
}

void power_init(power_machine_t *m, const power_inputs_t *in, uint32_t now_ms)
{
    if (in->acc)            go(m, PWR_RUNNING, now_ms);
    else if (in->pi_halted) go(m, PWR_HALTED, now_ms);
    else                    go(m, PWR_KEY_OFF, now_ms);
}

power_outputs_t power_step(power_machine_t *m, const power_inputs_t *in, uint32_t now_ms)
{
    /* Time spent in the current state. Unsigned maths handles the
       millisecond counter wrapping around after ~49 days. */
    uint32_t elapsed = now_ms - m->since_ms;

    switch (m->state) {
    case PWR_RUNNING:
        if (!in->acc) go(m, PWR_KEY_OFF, now_ms);
        break;

    case PWR_KEY_OFF:
        if (in->acc)                             go(m, PWR_RUNNING, now_ms);   /* quick stop: carry on */
        else if (in->pi_halted)                  go(m, PWR_HALTED, now_ms);    /* normal path */
        else if (elapsed >= PI_SELF_SHUTDOWN_MS) go(m, PWR_REQUESTED, now_ms); /* Pi forgot: ask it */
        break;

    case PWR_REQUESTED:
        /* Once asked, the Pi WILL shut down, even if the key comes back.
           So we wait for "halted" either way, then restart it if needed. */
        if (in->pi_halted || elapsed >= PI_HALT_TIMEOUT_MS) go(m, PWR_HALTED, now_ms);
        break;

    case PWR_HALTED:
        if (elapsed >= PI_HALT_SETTLE_MS) {
            /* A halted Pi only boots again after a power cycle */
            go(m, in->acc ? PWR_RESTARTING : PWR_OFF, now_ms);
        }
        break;

    case PWR_RESTARTING:
        if (elapsed >= PI_RESTART_OFF_MS) go(m, PWR_RUNNING, now_ms);
        break;

    case PWR_OFF:
        /* The latch is released; power disappears in a moment. If the key
           comes back first, ACC keeps the latch on, so boot the Pi again. */
        if (in->acc) go(m, PWR_RESTARTING, now_ms);
        break;
    }

    /* Outputs depend only on the (new) state */
    power_outputs_t out = {
        .amp_on = (m->state == PWR_RUNNING),
        .cam_en = (m->state == PWR_RUNNING),
        .pi_off = (m->state == PWR_OFF || m->state == PWR_RESTARTING),
        .shutdown_req = (m->state == PWR_REQUESTED),
        .latch_hold = (m->state != PWR_OFF),
    };
    return out;
}

bool power_hold(power_machine_t *m, uint32_t now_ms)
{
    /* Only while waiting for the Pi after key off, and only up to the limit */
    if (m->state != PWR_KEY_OFF || now_ms - m->key_off_ms >= MAX_KEY_OFF_HOLD_MS) {
        return false;
    }
    m->since_ms = now_ms;   /* restart the 60 s "Pi forgot to shut down" timer */
    return true;
}

const char *power_state_name(power_state_t s)
{
    static const char *const names[] = {"running", "key_off", "requested", "halted", "restarting", "off"};
    return (s <= PWR_OFF) ? names[s] : "?";
}
