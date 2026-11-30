// Kinetic Surf Report - wave rod over Wi-Fi
// One 28BYJ-48 (12 V) on a ULN2003 board, driven by an ESP32 that takes its commands from
// the Raspberry Pi over Wi-Fi instead of a USB cable. Only the ESP32 core libraries are used.
//
// Wiring (unchanged from the bench sketch):
//   ULN2003 IN1 -> GPIO 16 (RX2), IN2 -> GPIO 17 (TX2), IN3 -> GPIO 18, IN4 -> GPIO 19
//   ULN2003 "+" -> fused 12 V, ULN2003 "-" -> 12 V ground AND an ESP32 GND pin
//   ESP32 powered over its USB-C socket (phone charger or Mac). Never 12 V on any ESP32 pin.
//
// How it talks to the Pi: it joins the Wi-Fi below, looks the Pi up by name (falling back to
// PI_IP), and opens a TCP connection to the port that `surfcast listen --motor tcp:5555` or
// `surfcast --motor tcp:5555` is waiting on. The same one-line commands as the bench sketch
// arrive on that connection, and replies go back the same way (and to USB serial, for debugging):
//   a number  -> set speed in rpm (1 to 15), e.g. 10
//   f / r     -> one revolution forward / reverse
//   c         -> run continuously in reverse (the wave direction) until the next command
//   s         -> stop and switch the coils off
// If the Pi goes away the rod stops and the board keeps trying to reconnect every few seconds.

#include <WiFi.h>
#include <ESPmDNS.h>

// ---- fill these in before uploading ------------------------------------------------------
const char* WIFI_SSID = "YOUR-WIFI-NAME";
const char* WIFI_PASS = "YOUR-WIFI-PASSWORD";
const char* PI_HOST   = "raspberrypi";      // the Pi's hostname (found as raspberrypi.local)
const char* PI_IP     = "172.20.10.13";     // the Pi on the hotspot; used only if the name lookup fails
const uint16_t PI_PORT = 5555;
// -------------------------------------------------------------------------------------------

const int PINS[4] = {16, 17, 18, 19};
const long STEPS_PER_REV = 4096;          // half-steps per output revolution (about 64:1 gearbox)
const float MAX_RPM = 15.0;
const uint8_t SEQ[8] = {0b0001, 0b0011, 0b0010, 0b0110, 0b0100, 0b1100, 0b1000, 0b1001};

float rpm = 5.0;
int phase = 0;
bool continuous = false;

WiFiClient pi;
String lineFromPi, lineFromUsb;
unsigned long lastConnectAttempt = 0;
const unsigned long RECONNECT_MS = 3000;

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

// ---- replies go to the Pi (if connected) and to USB serial ----------------------------------

void reply(const String& text) {
  Serial.println(text);
  if (pi.connected()) pi.println(text);
}

void handle(String cmd) {
  cmd.trim();
  if (cmd.length() == 0) return;
  if (cmd == "f")      { continuous = false; turn(1, +1); reply("forward done"); }
  else if (cmd == "r") { continuous = false; turn(1, -1); reply("reverse done"); }
  else if (cmd == "c") { continuous = true;  reply("running; send s to stop"); }
  else if (cmd == "s") { continuous = false; coilsOff(); reply("stopped"); }
  else {
    float v = cmd.toFloat();
    if (v >= 1.0 && v <= MAX_RPM) { rpm = v; reply("rpm = " + String(rpm, 2)); }
    else reply("Send a number from 1 to 15, or f, r, c, s.");
  }
}

// Collect characters into a line and hand each complete line to handle().
void feed(Stream& in, String& line) {
  while (in.available()) {
    char ch = in.read();
    if (ch == '\n') { handle(line); line = ""; }
    else if (ch != '\r') line += ch;
  }
}

// ---- network ------------------------------------------------------------------------------

unsigned long wifiStartedAt = 0;

void connectWifi() {
  if (WiFi.status() == WL_CONNECTED) return;
  // Start (or, after 30 s without luck, restart) the join; in between just let it work.
  if (wifiStartedAt == 0 || millis() - wifiStartedAt > 30000) {
    if (wifiStartedAt != 0) WiFi.disconnect();
    Serial.print("wifi: joining "); Serial.println(WIFI_SSID);
    WiFi.mode(WIFI_STA);
    WiFi.setHostname("waverod");
    WiFi.begin(WIFI_SSID, WIFI_PASS);
    wifiStartedAt = millis();
  }
  for (int i = 0; i < 40 && WiFi.status() != WL_CONNECTED; i++) delay(250);  // up to 10 s
  if (WiFi.status() == WL_CONNECTED) {
    Serial.print("wifi: connected, address "); Serial.println(WiFi.localIP());
    MDNS.begin("waverod");
    wifiStartedAt = 0;
  } else {
    Serial.println("wifi: not connected yet (hotspot off, out of range, or wrong password)");
  }
}

IPAddress findPi() {
  IPAddress ip = MDNS.queryHost(PI_HOST, 2000);
  if (ip == IPAddress(0, 0, 0, 0)) {
    Serial.print("pi: name lookup failed, using "); Serial.println(PI_IP);
    ip.fromString(PI_IP);
  }
  return ip;
}

void connectPi() {
  if (pi.connected() || millis() - lastConnectAttempt < RECONNECT_MS) return;
  lastConnectAttempt = millis();
  if (WiFi.status() != WL_CONNECTED) { connectWifi(); return; }
  IPAddress ip = findPi();
  Serial.print("pi: connecting to "); Serial.print(ip); Serial.print(":"); Serial.println(PI_PORT);
  if (pi.connect(ip, PI_PORT, 2000)) {
    pi.setNoDelay(true);
    lineFromPi = "";
    reply("Ready. Send a number (rpm), f, r, c or s.");
  } else {
    Serial.println("pi: not answering (is surfcast running with --motor tcp:5555?)");
  }
}

// ---- main ---------------------------------------------------------------------------------

void setup() {
  Serial.begin(115200);
  for (int i = 0; i < 4; i++) pinMode(PINS[i], OUTPUT);
  coilsOff();
  delay(1000);
  Serial.println("Wave rod over Wi-Fi");
  connectWifi();
  connectPi();
}

void loop() {
  static bool wasConnected = false;
  bool isConnected = pi.connected();
  if (wasConnected && !isConnected) {            // the Pi went away: stop, then keep trying
    continuous = false;
    coilsOff();
    Serial.println("pi: link lost, rod stopped");
    pi.stop();
  }
  wasConnected = isConnected;

  if (!isConnected) connectPi();
  if (isConnected) feed(pi, lineFromPi);
  feed(Serial, lineFromUsb);
  if (continuous) stepOnce(-1);                 // reverse: the wave plate reads correctly this way
}
