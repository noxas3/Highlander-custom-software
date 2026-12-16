# Bench Hamish: an Arduino that pretends to be the car's CAN bus

Lets you test the real head unit (Pi + CAN HAT + cables) on the desk.
The Arduino answers the Pi's OBD questions exactly like the car would,
reports a fault code, and sends the steering angle for the camera lines.

## Parts
- Arduino Uno or Nano
- MCP2515 CAN module (the common blue board, **8 MHz crystal**)
- Optional: two 10k potentiometers (speed, steering) and a push button
- A 120 ohm terminator at each end of the bus (most modules and HATs have a jumper)

## Wiring
| MCP2515 module | Arduino |
|---|---|
| VCC | 5V |
| GND | GND |
| CS  | D10 |
| SO  | D12 |
| SI  | D11 |
| SCK | D13 |
| INT | not needed |

| Knob / button | Arduino |
|---|---|
| Speed pot: ends to 5V and GND, middle pin | A0 (0 to 80 mph) |
| Steering pot: ends to 5V and GND, middle pin | A1 (middle = straight) |
| Push button, other leg to GND | D4 (check engine light on/off) |

CAN bus: module **CAN-H to HAT CAN-H**, **CAN-L to HAT CAN-L**, and connect
the Arduino GND to the Pi GND. Switch on the 120 ohm terminator jumper on
both the module and the HAT.

## Software
1. Arduino IDE > Library Manager > install **mcp_can** (by coryjfowler).
2. Open `bench_car.ino`, pick your board, upload.
3. Serial Monitor at 115200 shows the pretend values.
4. On the Pi, start the head unit normally (not `--sim`), with `can0` up at
   500 kbps (deploy/80-can0.network does this). Without the Pico plugged in
   the screen will say "Pico offline", which is expected on the bench.

Quick check from the Pi without the head unit: `candump can0` should show
`025` (steering) messages 50 times a second.
