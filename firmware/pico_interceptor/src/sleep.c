/*
 * sleep.c - see sleep.h. RP2040 dormant mode, done by hand with the SDK's
 * clock and oscillator calls (the same steps pico-extras' sleep library uses).
 */
#include "sleep.h"

#include "config.h"
#include "hardware/clocks.h"
#include "hardware/gpio.h"
#include "hardware/pll.h"
#include "hardware/structs/rosc.h"
#include "hardware/structs/watchdog.h"
#include "hardware/watchdog.h"
#include "hardware/xosc.h"
#include "pico/stdlib.h"

/* Scratch registers 0-3 are ours (the SDK uses 4-7 for its own reboots) */
#define PARK_MAGIC 0x48414D50u   /* "HAMP": tells our notes apart from leftovers */

park_memory_t park_memory_load(void)
{
    park_memory_t mem = {false, 0};
    if (watchdog_hw->scratch[0] == PARK_MAGIC) {
        mem.parked = watchdog_hw->scratch[1] != 0;
        mem.door_wakes = watchdog_hw->scratch[2];
    }
    return mem;
}

void park_memory_save(const park_memory_t *mem)
{
    watchdog_hw->scratch[0] = PARK_MAGIC;
    watchdog_hw->scratch[1] = mem->parked ? 1u : 0u;
    watchdog_hw->scratch[2] = mem->door_wakes;
}

void sleep_until_woken(bool door_wake)
{
#if PICO_RP2040
    /* 1. Stop the watchdog: nothing runs while dormant, so nothing can feed it */
    hw_clear_bits(&watchdog_hw->ctrl, WATCHDOG_CTRL_ENABLE_BITS);

    /* 2. Choose what wakes us. The key wakes on a LOW LEVEL (the pin is
          active low), so a key already turned can't be missed. The door
          wakes on the moment it opens (a falling edge), so a door left
          open doesn't wake us again straight away. */
    gpio_set_dormant_irq_enabled(PIN_ACC_N, GPIO_IRQ_LEVEL_LOW, true);
#if ENABLE_DOOR_WAKE
    if (door_wake) gpio_set_dormant_irq_enabled(PIN_DOOR_N, GPIO_IRQ_EDGE_FALL, true);
#else
    (void)door_wake;
#endif

    /* 3. Run everything straight off the crystal (12 MHz), then stop the
          PLLs and the ring oscillator, so the crystal is the only clock left */
    clock_configure(clk_ref, CLOCKS_CLK_REF_CTRL_SRC_VALUE_XOSC_CLKSRC, 0, XOSC_HZ, XOSC_HZ);
    clock_configure(clk_sys, CLOCKS_CLK_SYS_CTRL_SRC_VALUE_CLK_REF, 0, XOSC_HZ, XOSC_HZ);
    clock_stop(clk_usb);
    clock_stop(clk_adc);
    clock_configure(clk_rtc, 0, CLOCKS_CLK_RTC_CTRL_AUXSRC_VALUE_XOSC_CLKSRC, XOSC_HZ, 46875);
    clock_configure(clk_peri, 0, CLOCKS_CLK_PERI_CTRL_AUXSRC_VALUE_XOSC_CLKSRC, XOSC_HZ, XOSC_HZ);
    pll_deinit(pll_sys);
    pll_deinit(pll_usb);
    rosc_hw->ctrl = (rosc_hw->ctrl & ~ROSC_CTRL_ENABLE_BITS) | (ROSC_CTRL_ENABLE_VALUE_DISABLE << ROSC_CTRL_ENABLE_LSB);

    /* 4. Stop the crystal too. The chip freezes HERE until a wake pin fires. */
    xosc_dormant();

    /* 5. Woken (running at 12 MHz off the crystal again): reboot cleanly.
          main() reads the park notes and decides what to do. */
    watchdog_reboot(0, 0, 0);
#else
    /* Pico 2 (RP2350): not written yet. Light sleep: wait for the key or the
       door by checking every 100 ms, then reboot (draws more than dormant). */
    hw_clear_bits(&watchdog_hw->ctrl, WATCHDOG_CTRL_ENABLE_BITS);
    while (gpio_get(PIN_ACC_N)) {
#if ENABLE_DOOR_WAKE
        if (door_wake && !gpio_get(PIN_DOOR_N)) break;
#endif
        sleep_ms(100);
    }
    watchdog_reboot(0, 0, 0);
#endif
    while (true) tight_loop_contents();   /* the reboot happens within a moment */
}
