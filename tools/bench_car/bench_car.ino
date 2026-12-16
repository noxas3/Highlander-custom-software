/*
 * bench_car.ino - a pretend Hamish (2019 Highlander) on a real CAN bus, for
 * testing the head unit on the bench without the car.
 *
 * What it does, like the real car would:
 *   - answers the Pi's OBD2 questions (service 01 live data) with believable
 *     numbers: speed, rpm, coolant, battery, fuel, air flow, fuel trims...
 *   - says which PIDs it supports (PID 00 / 20 / 40), leaving out oil temp
 *     and odometer so the screen shows "not on this car" for those
 *   - reports and clears fault codes (services 03, 07, 04)
 *   - answers Toyota's transmission temperature question (service 22,
 *     data ID 1627) from the "transmission computer" address 0x7E1
 *   - broadcasts the steering wheel angle on CAN ID 0x025, like a Toyota's
 *     steering sensor, so the camera guide lines bend
 *
 * Knobs and buttons:
 *   A0  potentiometer = speed (0 to 80 mph)
 *   A1  potentiometer = steering wheel (full left to full right, 1.5 turns each way)
 *   D4  push button to GND = check engine light: adds / removes fault code P0455
 *   (leave a pot out and that value just reads 0 / centre)
 *
 * Hardware: Arduino Uno or Nano + MCP2515 CAN module (8 MHz crystal).
 *   Module  -> Arduino:  VCC 5V, GND GND, CS D10, SO D12, SI D11, SCK D13
 *   (INT isn't needed: the sketch checks for messages itself)
 *   Module CAN-H / CAN-L -> Pi CAN HAT CAN-H / CAN-L, and join the grounds.
 *   Turn on the 120 ohm terminator at BOTH ends (module + HAT jumpers).
 *   Bus speed 500 kbps, the same as Hamish's OBD port.
 *
 * Library: "mcp_can" by coryjfowler (Arduino Library Manager: search mcp_can).
 *
 * Serial monitor at 115200 baud prints the pretend values once a second.
 */

#include <SPI.h>
#include <mcp_can.h>

// ------------------------------------------------------------------ pins
const int PIN_CAN_CS = 10;
const int PIN_SPEED_POT = A0;
const int PIN_STEER_POT = A1;
const int PIN_FAULT_BUTTON = 4;

MCP_CAN can(PIN_CAN_CS);

// ------------------------------------------------------------- CAN IDs
const unsigned long ID_BROADCAST = 0x7DF;    // "anyone listening?" OBD request
const unsigned long ID_ENGINE_REQ = 0x7E0;   // engine computer, asked directly
const unsigned long ID_ENGINE_RESP = 0x7E8;  // engine computer answers here
const unsigned long ID_TRANS_REQ = 0x7E1;    // transmission computer
const unsigned long ID_TRANS_RESP = 0x7E9;
const unsigned long ID_STEERING = 0x025;     // Toyota steering angle sensor broadcast

// The standard PIDs this pretend car has (same list as hamish/sim/ecu.py).
// 0x20 and 0x40 are in the list so the Pi knows to ask for the next blocks.
const byte SUPPORTED[] = {0x01, 0x04, 0x05, 0x06, 0x07, 0x0B, 0x0C, 0x0D, 0x0E, 0x0F, 0x10, 0x11,
                          0x1F, 0x20, 0x21, 0x2F, 0x31, 0x33, 0x3C, 0x40, 0x42, 0x44, 0x46, 0x49, 0x5E};

// ------------------------------------------------------- pretend car state
float speedMph = 0;       // from the speed knob
float steerDeg = 0;       // from the steering knob, + = turned left
float coolantF = 60;      // starts cold, warms up like a real engine
float transF = 75;        // transmission fluid warms more slowly
float fuelPct = 64;       // slowly goes down while "driving"
float throttlePct = 0;
float mafGps = 2.5;       // air flow, grams per second
bool faultOn = true;      // P0455 (EVAP leak) stored, check engine light on
unsigned long startMs = 0;

// ---------------------------------------------------------------- helpers
bool isSupported(byte pid) {
  for (byte i = 0; i < sizeof(SUPPORTED); i++) {
    if (SUPPORTED[i] == pid) return true;
  }
  return false;
}

// Degrees F -> the OBD temperature byte (degrees C + 40)
byte tempByte(float f) {
  float c = (f - 32.0) * 5.0 / 9.0 + 40.0;
  return (byte)constrain(c + 0.5, 0, 255);
}

// Percent -> the OBD 0..255 byte
byte pctByte(float pct) {
  return (byte)constrain(pct * 255.0 / 100.0 + 0.5, 0, 255);
}

// Send one "single frame" answer: byte 0 = how many data bytes follow.
// Unused bytes are padded so every frame is 8 bytes, like a real car.
void sendSingleFrame(unsigned long id, const byte *payload, byte len) {
  byte frame[8] = {0, 0xAA, 0xAA, 0xAA, 0xAA, 0xAA, 0xAA, 0xAA};
  frame[0] = len;
  for (byte i = 0; i < len && i < 7; i++) frame[1 + i] = payload[i];
  can.sendMsgBuf(id, 0, 8, frame);
}

// Fill "value" with the answer bytes (A, B, ...) for one live-data PID.
// Returns how many bytes, or 0 if this car doesn't have that PID.
byte livePid(byte pid, byte *value) {
  // "Which PIDs do you have?" blocks: 32 yes/no bits for the next 32 PIDs
  if (pid == 0x00 || pid == 0x20 || pid == 0x40) {
    if (pid != 0x00 && !isSupported(pid)) return 0;
    unsigned long bits = 0;
    for (byte i = 0; i < sizeof(SUPPORTED); i++) {
      byte p = SUPPORTED[i];
      if (p > pid && p <= pid + 32) bits |= 1UL << (31 - (p - pid - 1));
    }
    value[0] = bits >> 24; value[1] = bits >> 16; value[2] = bits >> 8; value[3] = bits;
    return 4;
  }
  if (!isSupported(pid)) return 0;

  float rpm = speedMph < 20 ? 700 + speedMph * 38 : 1100 + speedMph * 18;
  unsigned int raw;
  switch (pid) {
    case 0x01:  // check engine light + number of stored codes
      value[0] = faultOn ? 0x81 : 0x00; value[1] = 0x07; value[2] = 0xE5; value[3] = 0x00;
      return 4;
    case 0x04: value[0] = pctByte(min(100.0, throttlePct * 1.2 + 15)); return 1;   // engine load
    case 0x05: value[0] = tempByte(coolantF); return 1;                             // coolant
    case 0x06: value[0] = 130; return 1;                                            // short fuel trim +1.6 %
    case 0x07: value[0] = 125; return 1;                                            // long fuel trim -2.3 %
    case 0x0B: value[0] = (byte)(30 + throttlePct * 0.7); return 1;                 // manifold kPa
    case 0x0C: raw = (unsigned int)(rpm * 4); value[0] = raw >> 8; value[1] = raw; return 2;
    case 0x0D: value[0] = (byte)(speedMph / 0.621371 + 0.5); return 1;              // km/h
    case 0x0E: value[0] = (byte)((12 + speedMph / 10 + 64) * 2); return 1;          // timing advance
    case 0x0F: value[0] = tempByte(98); return 1;                                   // intake air
    case 0x10: raw = (unsigned int)(mafGps * 100); value[0] = raw >> 8; value[1] = raw; return 2;
    case 0x11: value[0] = pctByte(throttlePct); return 1;
    case 0x1F: raw = (millis() - startMs) / 1000; value[0] = raw >> 8; value[1] = raw; return 2;  // run time s
    case 0x21: raw = faultOn ? 42 : 0; value[0] = raw >> 8; value[1] = raw; return 2;  // km with light on
    case 0x2F: value[0] = pctByte(fuelPct); return 1;
    case 0x31: raw = 1320; value[0] = raw >> 8; value[1] = raw; return 2;           // km since codes cleared
    case 0x33: value[0] = 99; return 1;                                             // air pressure kPa
    case 0x3C: raw = (unsigned int)((((coolantF * 3.6) - 32) * 5 / 9 + 40) * 10);   // catalyst temp
      value[0] = raw >> 8; value[1] = raw; return 2;
    case 0x42: raw = 14100; value[0] = raw >> 8; value[1] = raw; return 2;          // 14.1 V
    case 0x44: value[0] = 0x80; value[1] = 0x00; return 2;                          // lambda 1.00
    case 0x46: value[0] = tempByte(88); return 1;                                   // outside air
    case 0x49: value[0] = pctByte(throttlePct); return 1;                           // gas pedal
    case 0x5E: raw = (unsigned int)(mafGps / 14.7 / 745.0 * 3600.0 * 20);           // fuel rate L/h x20
      value[0] = raw >> 8; value[1] = raw; return 2;
  }
  return 0;
}

// Handle one request frame sent to the engine computer
void engineRequest(const byte *data) {
  byte len = data[0] & 0x0F;
  if ((data[0] & 0xF0) != 0 || len < 1) return;   // only "single frame" requests
  byte service = data[1];
  byte out[7];

  if (service == 0x01 && len >= 2) {                // live data
    byte value[4];
    byte n = livePid(data[2], value);
    if (n == 0) return;                             // real ECUs stay quiet about PIDs they lack
    out[0] = 0x41; out[1] = data[2];
    for (byte i = 0; i < n; i++) out[2 + i] = value[i];
    sendSingleFrame(ID_ENGINE_RESP, out, 2 + n);
  } else if (service == 0x03 || service == 0x07) {  // stored / pending fault codes
    out[0] = service + 0x40;
    if (service == 0x03 && faultOn) {
      out[1] = 1; out[2] = 0x04; out[3] = 0x55;     // one code: P0455
      sendSingleFrame(ID_ENGINE_RESP, out, 4);
    } else {
      out[1] = 0;                                   // no codes
      sendSingleFrame(ID_ENGINE_RESP, out, 2);
    }
  } else if (service == 0x04) {                     // clear codes
    faultOn = false;
    out[0] = 0x44;
    sendSingleFrame(ID_ENGINE_RESP, out, 1);
    Serial.println(F("Codes cleared by the Pi"));
  }
}

// Toyota transmission temperature: 22 16 27 -> 62 16 27 A B
// where (A*459/255)+(B*1.6/255)-40 = degrees F (same as hamish/obd/pids.py)
void transRequest(const byte *data) {
  if (data[0] != 0x03 || data[1] != 0x22 || data[2] != 0x16 || data[3] != 0x27) return;
  float c = (transF - 32.0) * 5.0 / 9.0 + 40.0;
  byte a = (byte)constrain(c, 0, 255);
  byte b = (byte)((c - a) * 256);
  byte out[5] = {0x62, 0x16, 0x27, a, b};
  sendSingleFrame(ID_TRANS_RESP, out, 5);
}

// --------------------------------------------------------------- setup
void setup() {
  Serial.begin(115200);
  pinMode(PIN_FAULT_BUTTON, INPUT_PULLUP);
  startMs = millis();
  // 500 kbps, 8 MHz crystal, accept every message (we sort them out below)
  while (can.begin(MCP_ANY, CAN_500KBPS, MCP_8MHZ) != CAN_OK) {
    Serial.println(F("MCP2515 not found - check wiring and the 8 MHz crystal"));
    delay(1000);
  }
  can.setMode(MCP_NORMAL);
  Serial.println(F("Bench Hamish ready on CAN at 500 kbps"));
}

// ---------------------------------------------------------------- loop
void loop() {
  static unsigned long lastPhysics = 0, lastSteer = 0, lastPrint = 0;
  static bool buttonWas = false;
  unsigned long now = millis();

  // 1. Answer anything the Pi asked
  while (can.checkReceive() == CAN_MSGAVAIL) {
    unsigned long id;
    byte len, data[8];
    can.readMsgBuf(&id, &len, data);
    if (len < 2) continue;
    if (id == ID_BROADCAST || id == ID_ENGINE_REQ) engineRequest(data);
    else if (id == ID_TRANS_REQ) transRequest(data);
  }

  // 2. Read the knobs and update the pretend engine, 10 times a second
  if (now - lastPhysics >= 100) {
    float dt = (now - lastPhysics) / 1000.0;
    lastPhysics = now;
    float targetSpeed = analogRead(PIN_SPEED_POT) * 80.0 / 1023.0;
    float accel = (targetSpeed - speedMph) / max(dt, 0.01);
    speedMph = targetSpeed;
    steerDeg = (analogRead(PIN_STEER_POT) - 512) * 540.0 / 512.0;   // knob middle = straight
    throttlePct = constrain(speedMph * 0.8 + (speedMph > 0 ? 8 : 0) + accel * 2, 0, 100);
    mafGps = 2.5 + 0.45 * throttlePct;
    coolantF += (195 - coolantF) * 0.005 * dt;                        // thermostat ~195 F
    transF += (165 + throttlePct * 0.4 - transF) * 0.002 * dt;
    fuelPct = max(0.0, fuelPct - mafGps * dt / (14.7 * 2748.0) / 19.2 * 100);
  }

  // 3. Steering sensor broadcast, 50 times a second
  if (now - lastSteer >= 20) {
    lastSteer = now;
    int raw = (int)round(steerDeg / 1.5) & 0x0FFF;   // 12-bit signed, 1.5 degree steps
    byte frame[8] = {(byte)((raw >> 8) & 0x0F), (byte)(raw & 0xFF), 0, 0, 0, 0, 0, 0};
    can.sendMsgBuf(ID_STEERING, 0, 8, frame);
  }

  // 4. Fault button: each press adds or removes P0455
  bool down = digitalRead(PIN_FAULT_BUTTON) == LOW;
  if (down && !buttonWas) {
    faultOn = !faultOn;
    Serial.println(faultOn ? F("Check engine ON (P0455)") : F("Check engine OFF"));
    delay(30);   // crude debounce
  }
  buttonWas = down;

  // 5. Show what we're pretending, once a second
  if (now - lastPrint >= 1000) {
    lastPrint = now;
    Serial.print(F("speed ")); Serial.print(speedMph, 0);
    Serial.print(F(" mph  steer ")); Serial.print(steerDeg, 0);
    Serial.print(F(" deg  coolant ")); Serial.print(coolantF, 0);
    Serial.print(F(" F  trans ")); Serial.print(transF, 0);
    Serial.print(F(" F  fuel ")); Serial.print(fuelPct, 1);
    Serial.println(faultOn ? F("%  P0455") : F("%  no codes"));
  }
}
