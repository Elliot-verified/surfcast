// Kinetic Surf Report - wave rod over USB-C
// One 28BYJ-48 on a ULN2003 board, driven by an ESP32 that gets both its power and its
// commands through the USB-C cable from the Raspberry Pi (or a laptop). Nothing to solder:
// every connection is a Dupont jumper, and there is no separate 12 V supply.
//
// Wiring:
//   ULN2003 IN1 -> GPIO 16, IN2 -> GPIO 17, IN3 -> GPIO 18, IN4 -> GPIO 19
//   ULN2003 "+" -> ESP32 5V / VIN pin (the USB-C cable's 5 V, passed straight through)
//   ULN2003 "-" -> ESP32 GND
//   ESP32 USB-C socket -> a USB port on the Pi. That one cable is power and data.
//
// Use the 5 V 28BYJ-48 (the one normally sold with the ULN2003 board). A 12 V motor will
// turn on 5 V, but weakly; if the rod stalls, lower MAX_RPM or go back to the Wi-Fi sketch
// and its 12 V supply. The motor draws about 250 mA, well inside what a Pi USB port gives.
//
// On an ESP32-C3 use PINS = {4, 5, 6, 7}: GPIO 18 and 19 are its USB data lines.
// On a board with a native USB port (ESP32-S3/C3) turn on "USB CDC On Boot" in the Arduino
// Tools menu so Serial goes over the USB-C socket; the Pi then sees /dev/ttyACM0 instead of
// /dev/ttyUSB0. `surfcast --motor usb` finds either.
//
// Commands arrive as one line each at 115200 baud, the same as the Wi-Fi sketch:
//   a number  -> set speed in rpm (1 to 15), e.g. 10
//   f / r     -> one revolution forward / reverse
//   c         -> run continuously in reverse (the wave direction) until the next command
//   s         -> stop and switch the coils off
// If nothing has been heard for IDLE_STOP_MS (the Pi was unplugged or surfcast quit without
// saying s), the rod stops by itself so a forgotten board does not spin forever.

const int PINS[4] = {16, 17, 18, 19};
const long STEPS_PER_REV = 4096;          // half-steps per output revolution (about 64:1 gearbox)
const float MAX_RPM = 15.0;
const unsigned long IDLE_STOP_MS = 10UL * 60UL * 1000UL;   // 10 minutes
const uint8_t SEQ[8] = {0b0001, 0b0011, 0b0010, 0b0110, 0b0100, 0b1100, 0b1000, 0b1001};

float rpm = 5.0;
int phase = 0;
bool continuous = false;
String line;
unsigned long lastHeard = 0;

// ---- motor --------------------------------------------------------------------------------

unsigned long stepDelayUs() { return (unsigned long)(60.0e6 / (rpm * STEPS_PER_REV)); }

void writePhase() {
  for (int i = 0; i < 4; i++) digitalWrite(PINS[i], (SEQ[phase] >> i) & 1);
}

void coilsOff() {
  for (int i = 0; i < 4; i++) digitalWrite(PINS[i], LOW);
}

void stepOnce(int dir) {
  phase = (phase + dir + 8) % 8;
  writePhase();
  delayMicroseconds(stepDelayUs());
}

void turn(float revs, int dir) {
  long n = (long)(revs * STEPS_PER_REV);
  for (long i = 0; i < n; i++) {
    stepOnce(dir);
    if ((i & 0x3FF) == 0) yield();
  }
  coilsOff();
}

// ---- commands -----------------------------------------------------------------------------

void handle(String cmd) {
  cmd.trim();
  if (cmd.length() == 0) return;
  lastHeard = millis();
  if (cmd == "f")      { continuous = false; turn(1, +1); Serial.println("forward done"); }
  else if (cmd == "r") { continuous = false; turn(1, -1); Serial.println("reverse done"); }
  else if (cmd == "c") { continuous = true;  Serial.println("running; send s to stop"); }
  else if (cmd == "s") { continuous = false; coilsOff(); Serial.println("stopped"); }
  else {
    float v = cmd.toFloat();
    if (v >= 1.0 && v <= MAX_RPM) { rpm = v; Serial.println("rpm = " + String(rpm, 2)); }
    else Serial.println("Send a number from 1 to 15, or f, r, c, s.");
  }
}

// Collect characters into a line and hand each complete line to handle().
void feed() {
  while (Serial.available()) {
    char ch = Serial.read();
    if (ch == '\n') { handle(line); line = ""; }
    else if (ch != '\r') line += ch;
  }
}

// ---- main ---------------------------------------------------------------------------------

void setup() {
  Serial.begin(115200);
  for (int i = 0; i < 4; i++) pinMode(PINS[i], OUTPUT);
  coilsOff();
  delay(1000);
  lastHeard = millis();
  Serial.println("Wave rod over USB. Send a number (rpm), f, r, c or s.");
}

void loop() {
  feed();
  if (continuous && millis() - lastHeard > IDLE_STOP_MS) {
    continuous = false;
    coilsOff();
    Serial.println("stopped: nothing heard for 10 minutes");
  }
  if (continuous) stepOnce(-1);                 // reverse: the wave plate reads correctly this way
}
