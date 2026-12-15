/*
 * lin_frame.h - the maths of LIN frames (no hardware here, so it can be
 * unit-tested on a normal computer).
 *
 * A LIN frame on the wire looks like:
 *
 *   BREAK | SYNC (0x55) | PID | DATA[0..7] | CHECKSUM
 *   \______ header, sent by the master ___/ \__ response, sent by whoever owns this ID __/
 *
 * PID = 6-bit frame ID + 2 parity bits (to catch corrupted IDs).
 * CHECKSUM = "inverted sum with carry" over the data (classic, LIN 1.x)
 *            or over PID + data (enhanced, LIN 2.x). Toyota uses enhanced.
 */
#ifndef HAMISH_LIN_FRAME_H
#define HAMISH_LIN_FRAME_H

#include <stdbool.h>
#include <stdint.h>

/* Add the two parity bits to a 6-bit frame ID. */
uint8_t lin_protected_id(uint8_t frame_id);

/* Check a received PID's parity bits. Returns true if they are correct. */
bool lin_pid_parity_ok(uint8_t pid);

/* Checksum: pass the protected ID for "enhanced" (LIN 2.x), or 0 for "classic". */
uint8_t lin_checksum(uint8_t pid, const uint8_t *data, int len, bool enhanced);

#endif
