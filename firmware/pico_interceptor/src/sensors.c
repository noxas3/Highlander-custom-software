/*
 * sensors.c - cabin temperature/humidity (SHT41), vent temperature
 * (DS18B20), battery voltage and the car's on/off inputs.
 */
#include "sensors.h"

#include <math.h>

#include "config.h"
#include "hardware/adc.h"
#include "hardware/gpio.h"
#include "hardware/clocks.h"
#include "hardware/i2c.h"
#include "hardware/pwm.h"
#include "pico/stdlib.h"

#define SHT41_ADDR 0x44
#define SHT41_MEASURE_HIGH_PRECISION 0xFD

/* Dash dimmer timing: 125 MHz / 250 = 500 kHz ticks, so a 50 ms window is
   at most 25,000 ticks (the PWM counter only goes to 65,535) */
#define DIM_CLKDIV 250.0f
static unsigned dim_slice;
static uint32_t dim_started_us;

static float c_to_f(float c) { return c * 9.0f / 5.0f + 32.0f; }

#if ENABLE_TRAILER
/* Set by a pin interrupt whenever a trailer wire lights up (its pin falls),
   so a lamp feed that is pulsed fast to dim it can't slip between two 5 ms
   reads and look dark. Cleared each time the wire is read.
   Index: 0 = running lights, 1 = left, 2 = right. */
static volatile bool trl_lit_pulse[3];

static void trl_pin_irq(uint gpio, uint32_t events)
{
    (void)events;
    if (gpio == PIN_TRL_TAIL_N)       trl_lit_pulse[0] = true;
    else if (gpio == PIN_TRL_LEFT_N)  trl_lit_pulse[1] = true;
    else if (gpio == PIN_TRL_RIGHT_N) trl_lit_pulse[2] = true;
}

/* Lit right now, or lit up for a moment since the last read */
static bool trl_read(unsigned pin, int index)
{
    bool pulse = trl_lit_pulse[index];
    trl_lit_pulse[index] = false;
    return !gpio_get(pin) || pulse;     /* low pin = opto lit = 12 V at the plug */
}
#endif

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

    /* Car inputs come through PC817 opto boards (Rev E) with bare collector
       outputs, so the Pico's internal pull-ups are required (active low) */
    input_pullup(PIN_ACC_N);
    input_pullup(PIN_REVERSE_N);
    input_pullup(PIN_IG_N);
    input_pullup(PIN_ILL_N);
    input_pullup(PIN_DEFROST_BUTTON);   /* same pin as the door wire (GP7): pull-up either way */
#if ENABLE_TRAILER
    /* Trailer plug wires: same opto board type, same active-low wiring */
    input_pullup(PIN_TRL_TAIL_N);
    input_pullup(PIN_TRL_LEFT_N);
    input_pullup(PIN_TRL_RIGHT_N);
    /* ...and an interrupt on each falling edge (= lamp lighting up), see trl_read() */
    gpio_set_irq_enabled_with_callback(PIN_TRL_TAIL_N, GPIO_IRQ_EDGE_FALL, true, &trl_pin_irq);
    gpio_set_irq_enabled(PIN_TRL_LEFT_N, GPIO_IRQ_EDGE_FALL, true);
    gpio_set_irq_enabled(PIN_TRL_RIGHT_N, GPIO_IRQ_EDGE_FALL, true);
#endif

    /* Dash dimmer (ILL-): the PWM block counts clock ticks only while the
       pin is high, which measures how much of the time the lamps are lit */
    dim_slice = pwm_gpio_to_slice_num(PIN_DASH_DIM);
    pwm_config cfg = pwm_get_default_config();
    pwm_config_set_clkdiv_mode(&cfg, PWM_DIV_B_HIGH);
    pwm_config_set_clkdiv(&cfg, DIM_CLKDIV);
    pwm_init(dim_slice, &cfg, false);
    gpio_set_function(PIN_DASH_DIM, GPIO_FUNC_PWM);
    gpio_pull_up(PIN_DASH_DIM);

    /* "Pi halted": wired straight to Pi GPIO26 (Rev E, no board resistors),
       so the Pico's own pull-down keeps it low while the Pi is booting */
    gpio_init(PIN_PI_HALTED);
    gpio_set_dir(PIN_PI_HALTED, GPIO_IN);
    gpio_pull_down(PIN_PI_HALTED);

    adc_init();
    adc_gpio_init(PIN_VBAT_ADC);
    adc_gpio_init(PIN_SWC1_ADC);
    adc_gpio_init(PIN_SWC2_ADC);
    adc_set_temp_sensor_enabled(true);   /* ADC4 = the chip's own temperature sensor */
}

/* ---- dash dimmer duty measurement ---- */
void dim_measure_start(void)
{
    pwm_set_enabled(dim_slice, false);
    pwm_set_counter(dim_slice, 0);
    dim_started_us = time_us_32();
    pwm_set_enabled(dim_slice, true);
}

int dim_measure_percent(void)
{
    pwm_set_enabled(dim_slice, false);
    uint32_t elapsed_us = time_us_32() - dim_started_us;
    /* Ticks we'd have counted if the pin had been high the whole time */
    float full = (float)elapsed_us * ((float)clock_get_hz(clk_sys) / DIM_CLKDIV) / 1e6f;
    if (full <= 0) return 0;
    int pct = (int)(100.0f * (float)pwm_get_counter(dim_slice) / full + 0.5f);
    return pct < 0 ? 0 : pct > 100 ? 100 : pct;
}

bool acc_raw(void)        { return !gpio_get(PIN_ACC_N); }      /* low pin = key on */
bool reverse_raw(void)    { return !gpio_get(PIN_REVERSE_N); }
bool lights_raw(void)     { return !gpio_get(PIN_ILL_N); }      /* low pin = lights on */
bool defrost_button(void) { return !gpio_get(PIN_DEFROST_BUTTON); }
bool pi_halted(void)      { return gpio_get(PIN_PI_HALTED); }
#if ENABLE_DOOR_WAKE
bool door_open_raw(void)  { return !gpio_get(PIN_DOOR_N); }     /* low pin = door switch closed = door open */
#else
bool door_open_raw(void)  { return false; }
#endif
#if ENABLE_TRAILER
/* Trailer plug: true = 12 V on that wire at the plug now, or a moment ago */
bool trl_tail_raw(void)   { return trl_read(PIN_TRL_TAIL_N, 0); }
bool trl_left_raw(void)   { return trl_read(PIN_TRL_LEFT_N, 1); }
bool trl_right_raw(void)  { return trl_read(PIN_TRL_RIGHT_N, 2); }
#endif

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

/* Chip temperature, from the RP2040 datasheet formula: 27 C at 0.706 V,
   falling 1.721 mV per degree. Accurate to a few degrees, which is plenty
   to tell "hot box on a summer afternoon" from "fine". Averaged over 8
   readings because single ADC readings are noisy. */
float board_temp_c(void)
{
    adc_select_input(4);
    uint32_t sum = 0;
    for (int i = 0; i < 8; i++) sum += adc_read();
    float volts = (float)sum / 8.0f * 3.3f / 4095.0f;
    return 27.0f - (volts - 0.706f) / 0.001721f;
}

/* Raw steering-wheel button reading: wire 1 = ADC1 (GP27), wire 2 = ADC2 (GP28) */
int swc_raw(int channel)
{
    adc_select_input(channel == 1 ? 1 : 2);
    return adc_read();
}
