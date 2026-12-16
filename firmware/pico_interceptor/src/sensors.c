/*
 * sensors.c - cabin temperature/humidity (SHT41), vent temperature
 * (DS18B20), battery voltage and the car's on/off inputs.
 */
#include "sensors.h"

#include <math.h>

#include "config.h"
#include "hardware/adc.h"
#include "hardware/gpio.h"
#include "hardware/i2c.h"
#include "pico/stdlib.h"

#define SHT41_ADDR 0x44
#define SHT41_MEASURE_HIGH_PRECISION 0xFD

static float c_to_f(float c) { return c * 9.0f / 5.0f + 32.0f; }

/* Set a pin up as an input with a pull-up */
static void input_pullup(unsigned pin)
{
    gpio_init(pin);
    gpio_set_dir(pin, GPIO_IN);
    gpio_pull_up(pin);
}

void sensors_init(void)
{
    /* I2C for the SHT41 (pull-ups are on the board) */
    i2c_init(i2c0, 100 * 1000);
    gpio_set_function(PIN_I2C_SDA, GPIO_FUNC_I2C);
    gpio_set_function(PIN_I2C_SCL, GPIO_FUNC_I2C);

    /* Car inputs come through NPN inverters (active low) */
    input_pullup(PIN_ACC_N);
    input_pullup(PIN_REVERSE_N);
    input_pullup(PIN_IG_N);
    input_pullup(PIN_ILL_N);
    input_pullup(PIN_DEFROST_BUTTON);

    /* "Pi halted" has a 100k pull-down on the board */
    gpio_init(PIN_PI_HALTED);
    gpio_set_dir(PIN_PI_HALTED, GPIO_IN);

    adc_init();
    adc_gpio_init(PIN_VBAT_ADC);
    adc_gpio_init(PIN_SWC1_ADC);
    adc_gpio_init(PIN_SWC2_ADC);
}

bool acc_raw(void)        { return !gpio_get(PIN_ACC_N); }      /* low pin = key on */
bool reverse_raw(void)    { return !gpio_get(PIN_REVERSE_N); }
bool lights_raw(void)     { return !gpio_get(PIN_ILL_N); }      /* low pin = lights on */
bool defrost_button(void) { return !gpio_get(PIN_DEFROST_BUTTON); }
bool pi_halted(void)      { return gpio_get(PIN_PI_HALTED); }

float battery_volts(void)
{
    adc_select_input(0);  /* ADC0 = GP26 */
    return adc_read() * 3.3f / 4095.0f * VBAT_DIVIDER;
}

/*
 * The SHT41 needs ~9 ms to measure. Rather than wait, we ask for a
 * measurement on one call and collect it on the next (called every 1 s).
 */
void sensors_poll_cabin(float *cabin_f, float *humidity_pct)
{
    static bool measuring = false;
    uint8_t raw[6];

    if (measuring && i2c_read_timeout_us(i2c0, SHT41_ADDR, raw, 6, false, 2000) == 6) {
        uint16_t t = (uint16_t)(raw[0] << 8 | raw[1]);
        uint16_t h = (uint16_t)(raw[3] << 8 | raw[4]);
        /* Formulas from the SHT4x datasheet (CRC bytes raw[2]/raw[5] skipped in this skeleton) */
        *cabin_f = c_to_f(-45.0f + 175.0f * t / 65535.0f);
        float rh = -6.0f + 125.0f * h / 65535.0f;
        *humidity_pct = rh < 0 ? 0 : (rh > 100 ? 100 : rh);
    }
    uint8_t cmd = SHT41_MEASURE_HIGH_PRECISION;
    measuring = i2c_write_timeout_us(i2c0, SHT41_ADDR, &cmd, 1, false, 2000) == 1;
}

float sensors_vent_f(void)
{
    /* TODO: DS18B20 1-Wire driver on PIN_VENT_PROBE (e.g. via a PIO program).
       NAN tells the Pi "no reading" until it's written. */
    return NAN;
}
