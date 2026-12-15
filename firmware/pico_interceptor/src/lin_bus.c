/*
 * lin_bus.c - LIN on an RP2040 UART. See lin_bus.h.
 */
#include "lin_bus.h"

#include "config.h"
#include "hardware/gpio.h"
#include "lin_frame.h"
#include "pico/stdlib.h"

/* Bits in the UART data register above the 8 data bits */
#define UART_DR_BREAK_ERROR (1u << 10)  /* RX was held low longer than one byte = a LIN break */

/* A frame that stops halfway for this long is thrown away */
#define LIN_INTERBYTE_TIMEOUT_US 3000

void lin_init(lin_port_t *port, uart_inst_t *uart, unsigned tx_pin, unsigned rx_pin, unsigned slp_n_pin,
              uint32_t baud)
{
    *port = (lin_port_t){.uart = uart, .baud = baud, .state = LIN_WAIT_BREAK};
    uart_init(uart, baud);
    uart_set_format(uart, 8, 1, UART_PARITY_NONE);  /* LIN = 8 data bits, no parity, 1 stop bit */
    uart_set_fifo_enabled(uart, true);
    gpio_set_function(tx_pin, GPIO_FUNC_UART);
    gpio_set_function(rx_pin, GPIO_FUNC_UART);
    /* Wake the transceiver up (SLP_N high = normal mode) */
    gpio_init(slp_n_pin);
    gpio_set_dir(slp_n_pin, GPIO_OUT);
    gpio_put(slp_n_pin, 1);
}

/* Read one raw entry from the UART FIFO, including its error flags. -1 if empty. */
static int read_raw(lin_port_t *port)
{
    if (!uart_is_readable(port->uart)) return -1;
    return (int)(uart_get_hw(port->uart)->dr & 0xFFF);
}

lin_event_t lin_slave_poll(lin_port_t *port)
{
    lin_event_t event = LIN_EV_NONE;

    /* Throw away a half-received frame if the bus went quiet */
    if (port->state == LIN_DATA && time_us_32() - port->last_byte_us > LIN_INTERBYTE_TIMEOUT_US) {
        /* Someone else's response just ended: report what we got */
        if (port->count >= 2) {
            int len = port->count - 1;  /* last byte is the checksum */
            if (lin_checksum(port->pid, port->data, len, true) == port->data[len]) {
                port->last_frame_ms = to_ms_since_boot(get_absolute_time());
                event = LIN_EV_FRAME;
            }
        }
        port->state = LIN_WAIT_BREAK;
    }

    int raw;
    while (event == LIN_EV_NONE && (raw = read_raw(port)) >= 0) {
        port->last_byte_us = time_us_32();
        uint8_t byte = raw & 0xFF;

        if (raw & UART_DR_BREAK_ERROR) {      /* a break always starts a new frame */
            port->state = LIN_WAIT_SYNC;
            port->echo_to_skip = 0;
            continue;
        }
        if (port->echo_to_skip > 0) {         /* our own transmitted bytes coming back */
            port->echo_to_skip--;
            continue;
        }

        switch (port->state) {
        case LIN_WAIT_BREAK:
            break;  /* stray byte, ignore */
        case LIN_WAIT_SYNC:
            port->state = (byte == 0x55) ? LIN_WAIT_PID : LIN_WAIT_BREAK;
            break;
        case LIN_WAIT_PID:
            if (lin_pid_parity_ok(byte)) {
                port->pid = byte;
                port->count = 0;
                port->state = LIN_DATA;
                event = LIN_EV_HEADER;  /* caller decides now whether to answer */
            } else {
                port->state = LIN_WAIT_BREAK;
            }
            break;
        case LIN_DATA:
            if (port->count < (int)sizeof port->data) port->data[port->count++] = byte;
            break;
        }
    }
    return event;
}

void lin_slave_respond(lin_port_t *port, const uint8_t *data, int len)
{
    uint8_t checksum = lin_checksum(port->pid, data, len, true);
    uart_write_blocking(port->uart, data, (size_t)len);
    uart_write_blocking(port->uart, &checksum, 1);
    port->echo_to_skip = len + 1;  /* all of that will echo back */
    port->state = LIN_WAIT_BREAK;  /* our own response isn't a "frame" to report */
    port->last_frame_ms = to_ms_since_boot(get_absolute_time());
}

/* MASTER: send BREAK + SYNC + PID */
static void send_header(lin_port_t *port, uint8_t pid)
{
    uint32_t bit_us = 1000000u / port->baud;
    uart_tx_wait_blocking(port->uart);
    uart_set_break(port->uart, true);
    busy_wait_us(13 * bit_us);         /* break = at least 13 bits of 0 */
    uart_set_break(port->uart, false);
    busy_wait_us(bit_us);              /* break delimiter */
    uint8_t header[2] = {0x55, pid};
    uart_write_blocking(port->uart, header, 2);
}

/* Read one byte, giving up at the deadline. Skips break markers. */
static int read_byte_until(lin_port_t *port, uint32_t deadline_us)
{
    while ((int32_t)(deadline_us - time_us_32()) > 0) {
        int raw = read_raw(port);
        if (raw >= 0 && !(raw & UART_DR_BREAK_ERROR)) return raw & 0xFF;
    }
    return -1;
}

bool lin_master_read(lin_port_t *port, uint8_t frame_id, uint8_t *data, int len, uint32_t timeout_us)
{
    uint8_t pid = lin_protected_id(frame_id);
    while (read_raw(port) >= 0) { /* empty the RX FIFO first */ }
    send_header(port, pid);

    uint32_t deadline = time_us_32() + timeout_us;
    /* First our own sync + PID echo back */
    if (read_byte_until(port, deadline) != 0x55) return false;
    if (read_byte_until(port, deadline) != pid) return false;
    /* Then the slave's answer */
    for (int i = 0; i < len; i++) {
        int b = read_byte_until(port, deadline);
        if (b < 0) return false;  /* panel unplugged or asleep */
        data[i] = (uint8_t)b;
    }
    int checksum = read_byte_until(port, deadline);
    if (checksum != lin_checksum(pid, data, len, true)) return false;
    port->last_frame_ms = to_ms_since_boot(get_absolute_time());
    return true;
}

void lin_master_write(lin_port_t *port, uint8_t frame_id, const uint8_t *data, int len)
{
    uint8_t pid = lin_protected_id(frame_id);
    send_header(port, pid);
    uint8_t checksum = lin_checksum(pid, data, len, true);
    uart_write_blocking(port->uart, data, (size_t)len);
    uart_write_blocking(port->uart, &checksum, 1);
    uart_tx_wait_blocking(port->uart);
    while (read_raw(port) >= 0) { /* discard our own echo */ }
}
