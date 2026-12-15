/*
 * lin_bus.h - talking LIN through an RP2040 UART and a LIN transceiver chip
 * (TJA1021 / MCP2003).
 *
 * LIN is a single-wire bus, so everything we transmit also comes back on
 * our own RX pin ("echo"). The code below skips those echoed bytes.
 *
 * Two roles:
 *   * SLAVE (car side): wait for the A/C amplifier's header, then answer
 *     quickly (within a few milliseconds) if the header is for us.
 *   * MASTER (panel side): we send headers to the real panel and read its
 *     answer, like the amplifier normally would.
 */
#ifndef HAMISH_LIN_BUS_H
#define HAMISH_LIN_BUS_H

#include <stdbool.h>
#include <stdint.h>

#include "hardware/uart.h"

typedef enum {
    LIN_WAIT_BREAK,   /* idle, waiting for a break (start of a frame)   */
    LIN_WAIT_SYNC,    /* got a break, expecting 0x55                     */
    LIN_WAIT_PID,     /* got sync, expecting the protected ID            */
    LIN_DATA,         /* collecting the data + checksum bytes            */
} lin_rx_state_t;

typedef enum {
    LIN_EV_NONE = 0,
    LIN_EV_HEADER,    /* a valid header arrived: pid is set; respond now if it's ours */
    LIN_EV_FRAME,     /* a complete frame (someone else's response) arrived: pid + data set */
} lin_event_t;

typedef struct {
    uart_inst_t *uart;
    uint32_t baud;
    lin_rx_state_t state;
    uint8_t pid;
    uint8_t data[9];          /* up to 8 data bytes + checksum */
    int count;
    int echo_to_skip;         /* our own bytes still to come back on RX */
    uint32_t last_byte_us;    /* to time out half-received frames */
    uint32_t last_frame_ms;   /* when we last saw any valid frame (link health) */
} lin_port_t;

void lin_init(lin_port_t *port, uart_inst_t *uart, unsigned tx_pin, unsigned rx_pin, unsigned slp_n_pin,
              uint32_t baud);

/* SLAVE: call very often. Reads whatever bytes are waiting and reports events. */
lin_event_t lin_slave_poll(lin_port_t *port);

/* SLAVE: send our response (data + checksum) right after a header for our ID. */
void lin_slave_respond(lin_port_t *port, const uint8_t *data, int len);

/* MASTER: ask frame_id and read the answer. Returns true with len valid bytes in data. */
bool lin_master_read(lin_port_t *port, uint8_t frame_id, uint8_t *data, int len, uint32_t timeout_us);

/* MASTER: publish a frame ourselves (header + data + checksum). */
void lin_master_write(lin_port_t *port, uint8_t frame_id, const uint8_t *data, int len);

#endif
