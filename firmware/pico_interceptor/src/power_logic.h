/*
 * power_logic.h - the key-off / safe-shutdown state machine.
 *
 * Pure logic: it gets the inputs and the time, and says what the outputs
 * should be. main.c reads the real pins and writes the real pins. Keeping
 * the decisions here means they can be tested on a PC (test/test_power.c).
 *
 * The normal story:
 *   1. Key off. Amp off at once (no speaker thump), camera off.
 *   2. The Pi sees ACC=0 in our STATUS line, shows a short (3 s) countdown on the
 *      screen, then shuts itself down. When Linux is finished, its
 *      gpio-poweroff pin goes high ("halted").
 *   3. We wait 2 s more, switch the Pi's regulators off, then release the
 *      power latch, which turns the whole box off (< 20 uA from the battery).
 *
 * Backstops:
 *   * The Pi hasn't shut down 60 s after key off -> we pull its
 *     shutdown-request line low (it runs a clean shutdown).
 *   * Still no "halted" 60 s later -> we cut its power anyway.
 *   * Key comes back on before the Pi halts -> nothing happens, carry on.
 *   * Key comes back on after the Pi halted -> power-cycle the Pi so it boots.
 *
 * Keeping the screen on after key off (the drive report's "Keep showing"):
 *   The Pi sends HOLD every few seconds while the driver wants the screen up.
 *   Each HOLD restarts the 60 s "Pi forgot" timer, but never past
 *   MAX_KEY_OFF_HOLD_MS (15 min) after the key went off, so a Pi stuck
 *   sending HOLD can't flatten the car battery.
 */
#ifndef HAMISH_POWER_LOGIC_H
#define HAMISH_POWER_LOGIC_H

#include <stdbool.h>
#include <stdint.h>

typedef enum {
    PWR_RUNNING = 0,     /* key on, everything on                                  */
    PWR_KEY_OFF,         /* key off, waiting for the Pi to shut itself down         */
    PWR_REQUESTED,       /* we asked the Pi to shut down (backstop)                 */
    PWR_HALTED,          /* the Pi said it's halted; settling before cutting power  */
    PWR_RESTARTING,      /* key came back after a halt: Pi held off, then restarted */
    PWR_OFF,             /* Pi off, latch released: we're about to lose power too   */
} power_state_t;

typedef struct {
    bool acc;            /* key in ACC/ON (already debounced, true = on) */
    bool pi_halted;      /* Pi's gpio-poweroff pin is high               */
} power_inputs_t;

typedef struct {
    bool amp_on;
    bool cam_en;
    bool pi_off;          /* true = Pi regulators switched OFF          */
    bool shutdown_req;    /* true = pull the Pi's shutdown line low      */
    bool latch_hold;      /* false = let the power latch switch off      */
} power_outputs_t;

typedef struct {
    power_state_t state;
    uint32_t since_ms;   /* when we entered the current state */
    uint32_t key_off_ms; /* when the key went off (for the HOLD limit) */
} power_machine_t;

/*
 * Start the state machine. After a Pico reset we re-derive the state from
 * the pins instead of assuming "running": key off + Pi not halted = go
 * straight into the key-off wait (timer from 0); key off + Pi halted =
 * straight to the settle-then-cut step.
 */
void power_init(power_machine_t *m, const power_inputs_t *in, uint32_t now_ms);

/* Call often (every loop). Returns the outputs to apply to the pins. */
power_outputs_t power_step(power_machine_t *m, const power_inputs_t *in, uint32_t now_ms);

/* The Pi asked to stay on a little longer (HOLD). Returns true if granted. */
bool power_hold(power_machine_t *m, uint32_t now_ms);

const char *power_state_name(power_state_t s);

#endif
