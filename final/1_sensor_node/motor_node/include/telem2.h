// MAVLink link to the Pixhawk TELEM2 port, so the laptop needs no cable to the drone.
//   GPIO18 (RX) <- TELEM2 pin 2 (TX)   GPIO17 (TX) -> TELEM2 pin 3 (RX)   GND = pin 6, 57600 baud
//
//   out  skycheck/fc/power  {"voltage","current","cells","src":"telem2"} twice a second
//   out  skycheck/fc/motor  answer to a motor command {"motor","ok","error"}
//   in   skycheck/cmd/motor {"motor":"1".."4","pct":15,"secs":7}  or  {"stop":true}
//        {"motor":"all","pct":15,"step":0,"secs":7} spins all four together, motor m at
//        pct + (m-1)*step. The Pixhawk test command is for one motor, but every motor keeps its
//        last speed until the test ends (ArduCopter motor_test.cpp, _output_test_seq), so four
//        quick commands run all four. Mission Planner's "Test all motors" does the same.
//
// Motor rules are checked HERE, next to the hardware, whoever sends the command: disarmed only,
// one command at a time, at most 20 % and 8 s, battery above 3.4 V per cell. The Pixhawk stops
// the motor by itself after the given time, also if Wi-Fi or this board dies.
//
// After a check (skycheck/status):
//   1. The verdict goes to the Pixhawk as STATUSTEXT, component 191 (companion computer). ArduPilot
//      passes it on, so Mission Planner shows it under Messages.
//   2. Only if the laptop asks ("arm_lock":true): arming is blocked with the aux function "Motor
//      emergency stop" (31), which fails the pre-arm check "Motors Emergency Stopped" (ArduCopter
//      4.5.7, AP_Arming::estop_checks). It is NEVER sent while armed, because in flight it would
//      stop the motors. No parameter is changed: restarting the Pixhawk always removes it. We only
//      release a stop that we set ourselves, never one set by the pilot's switch.
//      The lock is remembered in flash: without that, a restart of this board left the Pixhawk
//      locked with nobody to release it, and it refused the next motor test (11 Dec 2026, 12:48).
//      Released by: a new motor test, a READY or CAUTION check, {"unlock":true} on skycheck/cmd/arm, a restart.
//
// Only the few MAVLink messages we need are handled (mavlink.io, common.xml).
#pragma once
#include <Arduino.h>
#include <Preferences.h>
#include <functional>

namespace telem2 {
const int MAX_PCT = 20, MAX_S = 8; const float CELL_STOP_V = 3.4;
const int ALL = 5;
struct Cmd { uint32_t at; bool stop; int motor; float pct, secs, step; };
struct Verdict { bool lock; uint8_t severity; char text[51]; };
static QueueHandle_t verdicts;
static bool wantLock = false, locked = false; static uint32_t lockAt = 0, lastBeat = 0;
static QueueHandle_t todo;
static std::function<void(const char *, const String &, int)> publish;   // topic, json, qos
static volatile float volt = 0, amp = 0; static volatile uint32_t lastRx = 0;
static int cells = 3, fcSys = 1; static bool armed = true, battery = false;

static uint16_t crcAdd(uint16_t c, uint8_t b) {                 // CRC-16/MCRF4XX
  b ^= c & 0xFF; b ^= b << 4;
  return (c >> 8) ^ (b << 8) ^ (b << 3) ^ (b >> 4);
}
static int crcExtra(uint32_t id) { return id == 0 ? 50 : id == 1 ? 124 : id == 76 ? 152 : id == 77 ? 143 : -1; }

static void sendFrame(uint8_t id, uint8_t extra, uint8_t sys, uint8_t comp, const uint8_t *p, int len) {
  static uint8_t seq = 0; uint8_t f[10 + 64 + 2] = {0xFD, 0, 0, 0, seq++, sys, comp, id, 0, 0};
  memcpy(f + 10, p, len);
  while (len > 1 && !f[10 + len - 1]) len--;                    // MAVLink 2 drops zeros at the end
  f[1] = len;
  uint16_t c = 0xFFFF; for (int i = 1; i < 10 + len; i++) c = crcAdd(c, f[i]);
  c = crcAdd(c, extra); f[10 + len] = c & 0xFF; f[11 + len] = c >> 8;
  Serial1.write(f, 12 + len);
}
static void command(uint16_t cmd, float p1, float p2 = 0, float p3 = 0, float p4 = 0, float p5 = 0) {
  uint8_t b[33] = {0};
  float p[7] = {p1, p2, p3, p4, p5, 0, 0}; memcpy(b, p, 28); memcpy(b + 28, &cmd, 2);
  b[30] = fcSys; b[31] = 1;
  sendFrame(76, 152, 255, 190, b, 33);
}
static void statusText(uint8_t severity, const char *t) {       // at most 50 characters
  uint8_t b[54] = {0}; b[0] = severity; strncpy((char *)b + 1, t, 50);
  sendFrame(253, 83, fcSys, 191, b, 54);
}
static void motorTest(int order, float pct, float secs) { command(209, order, 0, pct, secs, 1); }
static void stopAll() { for (int i = 1; i <= 4; i++) motorTest(i, 0, 0); }

static const int ORDER[5] = {0, 1, 3, 4, 2};                    // SkyCheck motor -> Pixhawk test order
static uint32_t busyUntil = 0, askedAt = 0; static int asked = 0;
static Cmd all; static int allSent = 4, acks = 0; static uint32_t tAll = 0;   // "all" in progress
static void reply(int motor, const char *error) {
  publish("skycheck/fc/motor", String("{\"motor\":\"") + (motor == ALL ? String("all") : String(motor)) + "\",\"ok\":" + (error ? "false" : "true") +
          ",\"error\":" + (error ? String("\"") + error + "\"" : String("null")) + "}", 1);
}
static void tellLock(const char *error) {
  publish("skycheck/fc/arm", String("{\"locked\":") + (locked ? "true" : "false") +
          ",\"error\":" + (error ? String("\"") + error + "\"" : String("null")) + "}", 1);
}
static void saveLock(bool on) { locked = on; Preferences f; if (f.begin("telem2", false)) { f.putBool("locked", on); f.end(); } }
static void setLock(bool on) { command(218, 31, on ? 2 : 0); saveLock(on); tellLock(nullptr); }
static void handle(uint32_t id, const uint8_t *p) {
  lastRx = millis();
  if (id == 0) {                                                // HEARTBEAT
    bool back = lastBeat && lastRx - lastBeat > 4000;           // the Pixhawk was off: its stop is gone
    armed = p[6] & 128; lastBeat = lastRx;
    if (back && locked && !armed) { wantLock = false; setLock(false); }
  }
  else if (id == 77) {                                          // COMMAND_ACK
    uint16_t cmd; memcpy(&cmd, p, 2);
    if (cmd == 209 && asked) {
      if (!p[2] && asked == ALL && ++acks < 4) return;          // wait for all four answers
      if (p[2]) { busyUntil = 0; allSent = 4; if (asked == ALL) stopAll(); }
      reply(asked, p[2] ? "Pixhawk refused the motor test" : nullptr);
      asked = 0;
    } else if (cmd == 218 && p[2]) { saveLock(false); wantLock = false; tellLock("Pixhawk refused the arming block"); }
  } else if (id == 1) {                                         // SYS_STATUS
    uint16_t mv; int16_t ca; memcpy(&mv, p + 14, 2); memcpy(&ca, p + 16, 2);
    volt = mv == 65535 ? 0 : mv / 1000.0f; amp = ca / 100.0f;
    if (volt < 3) { battery = false; return; }                  // USB power only
    if (!battery) { battery = true; cells = volt > 12.75 ? 4 : 3; }
    if (millis() < busyUntil && volt < CELL_STOP_V * cells) stopAll();
    publish("skycheck/fc/power", String("{\"voltage\":") + String(volt, 2) + ",\"current\":" + String(amp, 2) +
            ",\"cells\":" + cells + ",\"src\":\"telem2\"}", 0);
  }
}
static void parse(uint8_t b) {                                  // MAVLink 1 and 2 frames
  static uint8_t f[300]; static int n = 0;
  if (n == 0 && b != 0xFD && b != 0xFE) return;
  f[n++] = b;
  bool v2 = f[0] == 0xFD; int head = v2 ? 10 : 6;
  if (n < head) return;
  int len = f[1], body = head + len, total = body + 2 + (v2 && (f[2] & 1) ? 13 : 0);
  if (n < total) return;
  n = 0;
  uint32_t id = v2 ? f[7] | f[8] << 8 | f[9] << 16 : f[5]; int extra = crcExtra(id);
  if (extra < 0 || f[v2 ? 6 : 4] != 1) return;                  // only the autopilot itself
  uint16_t c = 0xFFFF; for (int i = 1; i < body; i++) c = crcAdd(c, f[i]);
  c = crcAdd(c, extra);
  if (f[body] != (c & 0xFF) || f[body + 1] != c >> 8) return;
  uint8_t p[64] = {0}; memcpy(p, f + head, min(len, 64));       // put the dropped zeros back
  fcSys = f[v2 ? 5 : 3]; handle(id, p);
}
static void obey(const Cmd &c) {
  if (c.stop) { allSent = 4; stopAll(); busyUntil = 0; asked = 0; return; }
  float top = c.motor == ALL ? c.pct + 3 * c.step : c.pct;      // fastest motor
  uint32_t now = millis();
  const char *e = c.motor < 1 || c.motor > ALL ? "bad motor number"
    : !(c.pct >= 1 && c.step >= 0 && top <= MAX_PCT) ? "throttle must be 1-20 %"
    : !(c.secs >= 1 && c.secs <= MAX_S) ? "time must be 1-8 s"
    : now - c.at > 2000 ? "command too old"
    : !lastRx || now - lastRx > 3000 ? "no data from the Pixhawk"
    : !battery ? "no battery connected"
    : volt < CELL_STOP_V * cells ? "battery too low"
    : armed ? "the Pixhawk is armed"
    : now < busyUntil ? "another motor is still running" : nullptr;
  if (e) { reply(c.motor, e); return; }
  if (locked) { setLock(false); vTaskDelay(pdMS_TO_TICKS(100)); }   // the motor test needs it off
  if (wantLock) lockAt = now + 20000;                           // put it back if this check never ends
  if (c.motor == ALL) { all = c; allSent = 0; acks = 0; tAll = 0; }
  else motorTest(ORDER[c.motor], c.pct, c.secs);
  busyUntil = now + c.secs * 1000 + (c.motor == ALL ? 1000 : 500); asked = c.motor; askedAt = now;
}
static void task(void *) {
  uint32_t tAsk = 0; Cmd c; static Verdict v;
  for (;;) {
    while (Serial1.available()) parse(Serial1.read());
    while (xQueueReceive(todo, &c, 0)) obey(c);
    while (xQueueReceive(verdicts, &v, 0)) {
      if (v.text[0]) statusText(v.severity, v.text);
      wantLock = v.lock; lockAt = millis() + 2000;
      if (!wantLock && locked) setLock(false);
    }
    if (wantLock && !locked && !armed && millis() > lockAt && millis() > busyUntil && lastBeat && millis() - lastBeat < 1500)
      setLock(true);
    if (allSent < 4 && millis() - tAll >= 120) {                 // long enough for each to take effect
      tAll = millis(); allSent++;
      motorTest(ORDER[allSent], all.pct + (allSent - 1) * all.step, all.secs);
    }
    if (asked && millis() - askedAt > 3000) { allSent = 4; stopAll(); int m = asked; asked = 0; busyUntil = 0; reply(m, "no answer from the Pixhawk"); }
    if (millis() - tAsk > 5000) { tAsk = millis(); command(511, 1, 500000); }   // SYS_STATUS twice a second
    vTaskDelay(pdMS_TO_TICKS(5));
  }
}
static void begin() {
  todo = xQueueCreate(8, sizeof(Cmd)); verdicts = xQueueCreate(4, sizeof(Verdict));
  Preferences f; if (f.begin("telem2", true)) { locked = f.getBool("locked", false); f.end(); }
  Serial1.setRxBufferSize(2048); Serial1.begin(57600, SERIAL_8N1, 18, 17);
  xTaskCreatePinnedToCore(task, "telem2", 6144, nullptr, 2, nullptr, 0);
}
// Called from the MQTT callback. The text is our own small JSON.
static void onCommand(const String &j) {
  auto num = [&](const char *k) { int i = j.indexOf(String("\"") + k + "\""); if (i < 0) return -1.0f;
    i = j.indexOf(':', i) + 1; while (i < (int)j.length() && (j[i] == ' ' || j[i] == '"')) i++; return j.substring(i).toFloat(); };
  Cmd c = {millis(), j.indexOf("\"stop\"") >= 0, j.indexOf("\"all\"") >= 0 ? ALL : (int)num("motor"), num("pct"), num("secs"), 0};
  if (j.indexOf("\"step\"") >= 0) c.step = num("step");
  if (todo) xQueueSend(todo, &c, 0);
}
// A new verdict from the laptop. "fc_text" is the short text for Mission Planner.
static void onVerdict(const String &j, int level) {             // 0 NOT READY, 1 READY, 2 CAUTION
  Verdict v = {}; v.lock = level == 0 && j.indexOf("\"arm_lock\": true") >= 0;
  v.severity = level == 0 ? 3 : level == 2 ? 4 : 5;             // error, warning, notice
  int i = j.indexOf("\"fc_text\": \""); if (i >= 0) { i += 12; j.substring(i, j.indexOf('"', i)).toCharArray(v.text, 51); }
  if (verdicts) xQueueSend(verdicts, &v, 0);
}
static void onUnlock() { Verdict v = {}; if (verdicts) xQueueSend(verdicts, &v, 0); }
static String info() {
  bool link = lastRx && millis() - lastRx < 3000;
  return String("\"fc_link\":") + (link ? 1 : 0) + (link && battery ? ",\"batt_v\":" + String(volt, 2) : "");
}
}  // namespace telem2
