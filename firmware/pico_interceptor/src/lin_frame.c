/*
 * lin_frame.c - LIN parity and checksum maths. See lin_frame.h.
 */
#include "lin_frame.h"

/* Bit number n of x, as 0 or 1 */
#define BIT(x, n) (((x) >> (n)) & 1u)

uint8_t lin_protected_id(uint8_t frame_id)
{
    uint8_t id = frame_id & 0x3F;  /* frame IDs are only 6 bits */
    /* P0 = ID0 xor ID1 xor ID2 xor ID4 */
    uint8_t p0 = BIT(id, 0) ^ BIT(id, 1) ^ BIT(id, 2) ^ BIT(id, 4);
    /* P1 = NOT(ID1 xor ID3 xor ID4 xor ID5) */
    uint8_t p1 = (uint8_t)(~(BIT(id, 1) ^ BIT(id, 3) ^ BIT(id, 4) ^ BIT(id, 5)) & 1u);
    return (uint8_t)(id | (p0 << 6) | (p1 << 7));
}

bool lin_pid_parity_ok(uint8_t pid)
{
    /* Recompute the parity from the 6 ID bits and compare */
    return lin_protected_id(pid & 0x3F) == pid;
}

uint8_t lin_checksum(uint8_t pid, const uint8_t *data, int len, bool enhanced)
{
    /*
     * Add every byte. Whenever the sum goes past 255, wrap the extra
     * "carry" back into the bottom (that's the "with carry" part).
     * Finally invert all the bits.
     */
    uint16_t sum = enhanced ? pid : 0;
    for (int i = 0; i < len; i++) {
        sum += data[i];
        if (sum > 0xFF) {
            sum -= 0xFF;
        }
    }
    return (uint8_t)(~sum & 0xFF);
}
