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
    m->halt_seen = false;
    if (s == PWR_KEY_OFF) m->key_off_ms = now_ms;
}

/* Key on with the Pi off: start it, unless the box is too hot (heat-safe start) */
static power_state_t start_state(const power_inputs_t *in)
{
    return (in->too_hot && !in->reverse) ? PWR_HEAT_WAIT : PWR_RUNNING;
}

void power_init(power_machine_t *m, const power_inputs_t *in, bool was_parked, uint32_t now_ms)
{
    if (was_parked) {
        /* We woke up (or reset) while parked: the Pi is already off */
        if (in->acc)                                               go(m, start_state(in), now_ms);
        else if (in->door_opened && in->door_wake_ok && !in->too_hot) go(m, PWR_DOOR_WAIT, now_ms);
        else                                                       go(m, PWR_OFF, now_ms);
        return;
    }
    /* Not parked: the Pi may be running, so never cut it off from here */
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
        if (!in->acc)          go(m, PWR_KEY_OFF, now_ms);
        else if (in->pi_frozen) go(m, PWR_RESTARTING, now_ms);   /* frozen Pi: power-cycle it */
        else if (!in->pi_halted) m->halt_seen = false;
        else if (!m->halt_seen) {
            /* The key came back while the Pi was already shutting down. Wait
               a second to be sure: a blip on the pin must not cut a running Pi */
            m->halt_seen = true;
            m->halt_ms = now_ms;
        }
        else if (now_ms - m->halt_ms >= PI_HALTED_RUNNING_MS) go(m, PWR_HALTED, now_ms);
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
        if (elapsed >= PI_RESTART_OFF_MS) go(m, in->acc ? start_state(in) : PWR_OFF, now_ms);
        break;

    case PWR_OFF:
        /* Parked: the latch is released, the Pi is off. If the key comes
           back, ACC keeps the latch on, so boot the Pi again (after the
           restart pause, in case it only just halted). */
        if (in->acc) go(m, PWR_RESTARTING, now_ms);
        else if (in->door_opened && in->door_wake_ok && !in->too_hot) go(m, PWR_DOOR_WAIT, now_ms);
        break;

    case PWR_HEAT_WAIT:
        if (!in->acc) go(m, PWR_OFF, now_ms);                      /* gave up before it cooled */
        else if (!in->too_hot || in->reverse || elapsed >= HEAT_MAX_WAIT_MS) go(m, PWR_RUNNING, now_ms);
        break;

    case PWR_DOOR_WAIT:
        if (in->acc)                         go(m, PWR_RUNNING, now_ms);  /* key turned: carry on */
        else if (elapsed >= DOOR_WAKE_MS)    go(m, PWR_KEY_OFF, now_ms);  /* nobody drove: shut down */
        break;
    }

    /* Outputs depend only on the (new) state */
    power_outputs_t out = {
        .amp_on = (m->state == PWR_RUNNING),
        .cam_en = (m->state == PWR_RUNNING),
        .pi_off = (m->state == PWR_OFF || m->state == PWR_RESTARTING || m->state == PWR_HEAT_WAIT),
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

bool power_should_sleep(const power_machine_t *m, const power_inputs_t *in, uint32_t now_ms)
{
    return m->state == PWR_OFF && !in->acc && now_ms - m->since_ms >= PARK_SLEEP_DELAY_MS;
}

const char *power_state_name(power_state_t s)
{
    static const char *const names[] = {"running", "key_off", "requested", "halted", "restarting", "off",
                                        "heat_wait", "door_wait"};
    return (s <= PWR_DOOR_WAIT) ? names[s] : "?";
}
