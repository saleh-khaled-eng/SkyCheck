// SkyCheck motor_node: the EDGE node. No USB cable: everything goes over Wi-Fi + MQTT.
//
//   4 accelerometers --I2C--> ESP32-S3: RMS + FFT here --Wi-Fi/MQTT--> laptop (fog)
//   laptop decides READY / NOT READY --MQTT--> LEDs + buzzer here
//
// Topics   publish   skycheck/node/motor_node/status   online / offline (Last Will), retained
//                    skycheck/motor_node/result        one finished test (QoS 1)
//                    skycheck/motor_node/live          small heartbeat every 2 s (QoS 0)
//                    skycheck/motor_node/vib           live vibration and sound, 3 per second (QoS 0)
//                    skycheck/motor_node/env           temperature and humidity (DHT) every 5 s
//                    skycheck/motor_node/pong          echo of cmd/ping, to measure latency
//          subscribe skycheck/cmd/start, skycheck/cmd/ping, skycheck/status
//          skycheck/fc/... and skycheck/cmd/motor: see telem2.h
//
// LEDs     red blinking = no Wi-Fi/MQTT, both on = measuring,
//          green = READY, red = NOT READY, green/red in turn = CAUTION
#include <Arduino.h>
#include <ESPmDNS.h>
#include <WiFi.h>
#include <Wire.h>
#include <driver/i2s.h>
#include <mqtt_client.h>
#include "ca_cert.h"
#include "mqtt_secrets.h"
#include "wifi_secrets.h"
#include "telem2.h"

// ---------------------------------------------------------------- pins
#define PIN_GRN 11
#define PIN_RED 12
#define PIN_BUZ 13
#define T "skycheck/"

// ------------------------------------------------------------- sensors
// Motor number = ArduPilot Quad-X. Which MPU sits on which motor was found by
// spinning one motor at a time (notes/sensor_motor_map_2026-12-08.md).
struct Mpu { const char *motor; const char *pos; TwoWire *bus; uint8_t addr; bool ok; uint32_t err; };
Mpu mpus[4] = {
  {"1", "front_right", &Wire,  0x69, false, 0},   // M2, front right
  {"2", "rear_left", &Wire1, 0x69, false, 0},   // M4, rear left
  {"3", "front_left", &Wire,  0x68, false, 0},   // M1, front left
  {"4", "rear_right", &Wire1, 0x68, false, 0},   // M3, rear right
};

static bool wr(Mpu &m, uint8_t reg, uint8_t v) {
  m.bus->beginTransmission(m.addr); m.bus->write(reg); m.bus->write(v);
  return m.bus->endTransmission() == 0;
}
static bool rd(Mpu &m, uint8_t reg, uint8_t *b, size_t n) {
  m.bus->beginTransmission(m.addr); m.bus->write(reg);
  if (m.bus->endTransmission(false) != 0) return false;
  if (m.bus->requestFrom(m.addr, (uint8_t)n) != n) return false;
  for (size_t i = 0; i < n; i++) b[i] = m.bus->read();
  return true;
}
static void initMpu(Mpu &m) {
  uint8_t who;
  m.ok = rd(m, 0x75, &who, 1);        // any WHO_AM_I accepted: ours are MPU-6500 clones
  if (!m.ok) return;
  wr(m, 0x6B, 0x80); delay(100);      // reset
  wr(m, 0x6B, 0x01); delay(30);       // wake up
  wr(m, 0x1A, 0x01);                  // low-pass filter ~184 Hz
  wr(m, 0x1C, 0x10);                  // range +-8 g  (4096 counts per g)
  wr(m, 0x1D, 0x01);                  // MPU-6500 only: accel low-pass 184 Hz
}
// A bus with no pull-up hangs the ESP32 I2C driver, so check the lines first.
static bool lineUp(int pin) {
  pinMode(pin, INPUT_PULLDOWN); delay(2); bool up = digitalRead(pin);
  pinMode(pin, INPUT); return up;
}
// Sensor supply voltage in mV. The sensor boards tie SDA/SCL to their supply through
// resistors, so an idle I2C line shows that supply. Good = about 3000 or more.
static int railMv() {
  int best = 0;
  for (int p : {8, 4}) {
    pinMode(p, INPUT); analogReadMilliVolts(p); delay(2);
    int v = 0; for (int i = 0; i < 8; i++) v += analogReadMilliVolts(p);
    best = max(best, v / 8);
  }
  return best;
}
static String sensorList() {
  String j = "{";
  for (int i = 0; i < 4; i++) j += String(i ? "," : "") + "\"" + mpus[i].pos + "\":" + (mpus[i].ok ? 1 : 0);
  return j + "}";
}
static int sensorsOk() { int n = 0; for (auto &m : mpus) n += m.ok; return n; }
static void startSensors() {
  Wire.end(); Wire1.end();
  for (auto &m : mpus) m.ok = false;
  if (lineUp(8) && lineUp(9)) { Wire.begin(8, 9, 400000);  Wire.setTimeOut(10);  initMpu(mpus[0]); initMpu(mpus[2]); }
  else Serial.println("# bus 1 (GPIO8/9) has no pull-up: sensors not powered or wire open");
  if (lineUp(4) && lineUp(5)) { Wire1.begin(4, 5, 400000); Wire1.setTimeOut(10); initMpu(mpus[1]); initMpu(mpus[3]); }
  else Serial.println("# bus 2 (GPIO4/5) has no pull-up: sensors not powered or wire open");
  for (auto &m : mpus) Serial.printf("# motor %s sensor %s\n", m.motor, m.ok ? "OK" : "MISSING");
}

// ---------------------------------------------------------- microphone
static void micInit() {
  i2s_config_t c = {};
  c.mode = (i2s_mode_t)(I2S_MODE_MASTER | I2S_MODE_RX);
  c.sample_rate = 16000; c.bits_per_sample = I2S_BITS_PER_SAMPLE_32BIT;
  c.channel_format = I2S_CHANNEL_FMT_ONLY_LEFT; c.communication_format = I2S_COMM_FORMAT_STAND_I2S;
  c.dma_buf_count = 4; c.dma_buf_len = 256;
  i2s_pin_config_t p = {}; p.mck_io_num = I2S_PIN_NO_CHANGE;
  p.bck_io_num = 6; p.ws_io_num = 7; p.data_out_num = I2S_PIN_NO_CHANGE; p.data_in_num = 15;
  i2s_driver_install(I2S_NUM_0, &c, 0, NULL); i2s_set_pin(I2S_NUM_0, &p);
}
static void fft(float *re, float *im);
static double micPow[4];               // sound energy in 4 bands, summed over one test
static int micBlocks = 0;
// Level in dBFS (0 = loudest possible, about -45 = quiet room). Not calibrated dB SPL.
static float micLevel() {
  static int32_t buf[1024]; size_t got = 0;
  i2s_read(I2S_NUM_0, buf, sizeof(buf), &got, 100);
  int n = got / 4; if (!n) return NAN;
  double mean = 0, sum = 0;
  for (int i = 0; i < n; i++) mean += buf[i] >> 8;
  mean /= n;
  for (int i = 0; i < n; i++) { double v = (buf[i] >> 8) - mean; sum += v * v; }
  // Sound bands: 100-500, 500-1500, 1500-3500, 3500-8000 Hz (16 kHz / 256 = 62.5 Hz per bin)
  static float re[256], im[256]; const float edge[5] = {100, 500, 1500, 3500, 8000};
  for (int o = 0; o + 256 <= n; o += 256) {
    for (int i = 0; i < 256; i++) {
      re[i] = ((buf[o + i] >> 8) - mean) / 8388608.0 * (0.5f - 0.5f * cosf(2 * PI * i / 255)); im[i] = 0;
    }
    fft(re, im); micBlocks++;
    for (int k = 1; k < 128; k++) for (int b = 0; b < 4; b++)
      if (k * 62.5f >= edge[b] && k * 62.5f < edge[b + 1])
        micPow[b] += (re[k] * re[k] + im[k] * im[k]) * 2 / (0.375 * 256 * 256);
  }
  return sum > 0 ? 20 * log10(sqrt(sum / n) / 8388608.0) : NAN;
}

// ------------------------------------------------------- RMS and FFT
#define N 256                          // samples per block
#define FS 500                         // target sampling rate, Hz
static float smp[4][3][N];             // [sensor][axis][sample], in g
static float power_[4][N / 2];         // summed spectrum per sensor
static double varSum[4], varAxis[4][3];
static float fsReal = FS;

static void fft(float *re, float *im) {            // plain radix-2 FFT, size N
  for (int i = 1, j = 0; i < N; i++) {
    int bit = N >> 1; for (; j & bit; bit >>= 1) j ^= bit; j ^= bit;
    if (i < j) { std::swap(re[i], re[j]); std::swap(im[i], im[j]); }
  }
  for (int len = 2; len <= N; len <<= 1) {
    float a = -2 * PI / len;
    for (int i = 0; i < N; i += len) for (int k = 0; k < len / 2; k++) {
      float c = cosf(a * k), s = sinf(a * k);
      float xr = re[i + k + len / 2] * c - im[i + k + len / 2] * s;
      float xi = re[i + k + len / 2] * s + im[i + k + len / 2] * c;
      re[i + k + len / 2] = re[i + k] - xr; im[i + k + len / 2] = im[i + k] - xi;
      re[i + k] += xr; im[i + k] += xi;
    }
  }
}
// Read one block of N samples from all 4 sensors at a fixed rate.
static void sampleBlock(int n = N) {
  uint32_t t0 = micros(), next = t0;
  for (int i = 0; i < n; i++) {
    while ((int32_t)(micros() - next) < 0) {}
    next += 1000000 / FS;
    for (int s = 0; s < 4; s++) {
      uint8_t b[6]; bool r = mpus[s].ok && rd(mpus[s], 0x3B, b, 6);
      if (mpus[s].ok && !r) mpus[s].err++;
      for (int a = 0; a < 3; a++)
        smp[s][a][i] = r ? (int16_t)(b[2 * a] << 8 | b[2 * a + 1]) / 4096.0f : (i ? smp[s][a][i - 1] : 0);
    }
  }
  fsReal = n * 1e6f / (micros() - t0);
}
static void addFeatures() {
  static float re[N], im[N];
  for (int s = 0; s < 4; s++) for (int a = 0; a < 3; a++) {
    float mean = 0; for (float v : smp[s][a]) mean += v; mean /= N;
    double var = 0;
    for (int i = 0; i < N; i++) {
      float v = smp[s][a][i] - mean;               // remove gravity
      var += v * v;
      re[i] = v * (0.5f - 0.5f * cosf(2 * PI * i / (N - 1))); im[i] = 0;   // Hann window
    }
    varSum[s] += var / N; varAxis[s][a] += var / N;
    fft(re, im);
    for (int k = 0; k < N / 2; k++) power_[s][k] += re[k] * re[k] + im[k] * im[k];
  }
}

// --------------------------------------------------------------- MQTT
static esp_mqtt_client_handle_t mq;
static char mqUri[48], mqHost[32];
static volatile bool mqUp = false, startReq = false, newVerdict = false;
static volatile int verdict = -1;      // -1 unknown, 0 NOT READY, 1 READY, 2 CAUTION
static char phase[8] = "pre";
static volatile bool rawOn = false;    // recording mode: also send the raw samples (cmd/raw), off after power-on
static char testItem[12] = "";          // part to test alone, from cmd/test
static volatile uint32_t reconnects = 0;

static void onMqtt(void *, esp_event_base_t, int32_t id, void *data) {
  auto *e = (esp_mqtt_event_handle_t)data;
  if (id == MQTT_EVENT_CONNECTED) {
    mqUp = true; reconnects++;
    esp_mqtt_client_publish(mq, T "node/motor_node/status", "online", 0, 1, 1);
    esp_mqtt_client_subscribe(mq, T "cmd/start", 1);
    esp_mqtt_client_subscribe(mq, T "cmd/ping", 0);
    esp_mqtt_client_subscribe(mq, T "cmd/test", 1);
    esp_mqtt_client_subscribe(mq, T "cmd/motor", 1);
    esp_mqtt_client_subscribe(mq, T "cmd/arm", 1);
    esp_mqtt_client_subscribe(mq, T "cmd/raw", 1);
    esp_mqtt_client_subscribe(mq, T "status", 1);
    telem2::tellLock(nullptr);                     // is arming still blocked from before a restart?
  } else if (id == MQTT_EVENT_DISCONNECTED) {
    mqUp = false;
  } else if (id == MQTT_EVENT_DATA) {
    String topic(e->topic, e->topic_len), body(e->data, e->data_len);
    if (topic == T "cmd/start") {
      strcpy(phase, body.indexOf("\"post\"") >= 0 ? "post" : "pre"); startReq = true;
    } else if (topic == T "cmd/motor") {
      if (!e->retain) telem2::onCommand(body);     // a stored old command must never spin a motor
    } else if (topic == T "cmd/arm") {
      if (!e->retain && body.indexOf("\"unlock\"") >= 0) telem2::onUnlock();
    } else if (topic == T "cmd/raw") {
      rawOn = body == "on";
    } else if (topic == T "cmd/test") {
      body.toCharArray(testItem, sizeof(testItem));
    } else if (topic == T "cmd/ping") {
      esp_mqtt_client_publish(mq, T "motor_node/pong", e->data, e->data_len, 0, 0);
    } else if (topic == T "status") {
      verdict = body.indexOf("\"NOT READY\"") >= 0 ? 0 : body.indexOf("\"CAUTION\"") >= 0 ? 2 : 1;
      if (!e->retain) { newVerdict = true; telem2::onVerdict(body, verdict); }   // new results only
    }
  }
}
static void startMqtt() {
  // Find the laptop by its Windows name (mDNS), so a new IP needs no re-flash.
  MDNS.begin("skycheck-motor-node");
  IPAddress ip = MDNS.queryHost(MQTT_NAME, 3000);
  Serial.printf("# mDNS %s -> %s\n", MQTT_NAME, ip.toString().c_str());
  strcpy(mqHost, ip != IPAddress(0, 0, 0, 0) ? ip.toString().c_str() : MQTT_HOST);
  snprintf(mqUri, sizeof(mqUri), "mqtts://%s:%d", mqHost, MQTT_PORT);
  Serial.printf("# broker %s\n", mqUri);
  esp_mqtt_client_config_t c = {};
  c.uri = mqUri; c.client_id = "motor_node"; c.username = MQTT_USER; c.password = MQTT_PASS;
  // TLS: only a broker whose certificate was signed by OUR private CA is accepted.
  // The name check is off because we connect by IP and the hotspot can change that IP;
  // this CA signed only one certificate, the broker's, so no other server can pass.
  c.cert_pem = CA_CERT; c.skip_cert_common_name_check = true;
  c.keepalive = 10; c.reconnect_timeout_ms = 2000;
  c.lwt_topic = T "node/motor_node/status"; c.lwt_msg = "offline"; c.lwt_qos = 1; c.lwt_retain = 1;
  mq = esp_mqtt_client_init(&c);
  esp_mqtt_client_register_event(mq, (esp_mqtt_event_id_t)ESP_EVENT_ANY_ID, onMqtt, NULL);
  esp_mqtt_client_start(mq);
}
static String num(float v, int d) { return isnan(v) ? String("null") : String(v, d); }
static String netInfo() {
  return "\"ip\":\"" + WiFi.localIP().toString() + "\",\"rssi\":" + WiFi.RSSI() +
         ",\"uptime_s\":" + millis() / 1000 + ",\"connects\":" + reconnects + ",\"reset\":" + (int)esp_reset_reason();
}

// ------------------------------------------------------------ actuators
static void leds(bool g, bool r) { digitalWrite(PIN_GRN, g); digitalWrite(PIN_RED, r); }
static void beep(int n, int ms) {
  while (n--) { ledcWriteTone(0, 2500); delay(ms); ledcWriteTone(0, 0); delay(ms); }
}

// Start-up show: a rising melody, the two LEDs swap on every note, then a fast blink.
struct Note { uint16_t hz, ms; };
static void startupShow() {
  const Note tune[] = {{784, 110}, {1047, 110}, {1319, 110}, {1568, 170}, {1319, 90}, {1568, 110}, {2093, 320}};
  bool g = true;
  for (auto &n : tune) { leds(g, !g); g = !g; ledcWriteTone(0, n.hz); delay(n.ms); ledcWriteTone(0, 0); delay(25); }
  for (int i = 0; i < 10; i++) { leds(i % 2, i % 2); delay(50); }
  leds(0, 0);
}
// Two quick high notes + green blink: connected to the broker, ready for a test.
static void connectedSound() {
  for (int hz : {1568, 2093}) { leds(1, 0); ledcWriteTone(0, hz); delay(80); ledcWriteTone(0, 0); leds(0, 0); delay(50); }
}

// -------------------------------------------------- test one part alone
// Everything else is switched off first (also the mic clock), so the result belongs
// to this part only. rail_off / rail_on = sensor supply before and while it runs.
static bool oneWirePresent() {                     // DS18B20 answers a reset with a low pulse
  pinMode(14, INPUT_PULLUP); delay(2); if (!digitalRead(14)) return false;
  pinMode(14, OUTPUT); digitalWrite(14, LOW); delayMicroseconds(500);
  pinMode(14, INPUT_PULLUP); delayMicroseconds(70);
  bool low = !digitalRead(14); delayMicroseconds(400);
  return low && digitalRead(14);
}
// Temperature and humidity. DHT11 and DHT22 use the same protocol: 40 bits, a long high pulse = 1.
struct Env { float temp, hum; const char *type; bool ok; };
static Env dhtRead() {
  Env e = {NAN, NAN, "", false}; uint8_t d[5] = {0};
  pinMode(14, OUTPUT); digitalWrite(14, LOW); delay(20);
  pinMode(14, INPUT_PULLUP); delayMicroseconds(10);
  noInterrupts();                                  // about 5 ms: the pulses are only 26-70 us long
  bool ok = pulseIn(14, HIGH, 300) > 40;           // the sensor's "ready" pulse, about 80 us
  for (int i = 0; ok && i < 40; i++) {
    uint32_t w = pulseIn(14, HIGH, 200); ok = w > 0;
    d[i / 8] = d[i / 8] << 1 | (w > 45);
  }
  interrupts();
  if (!ok || (uint8_t)(d[0] + d[1] + d[2] + d[3]) != d[4] || !(d[0] | d[1] | d[2])) return e;
  if (d[0] > 3) {                                  // DHT11 sends whole percent; DHT22 sends 0-1000
    e.type = "DHT11"; e.hum = d[0]; e.temp = d[2] + (d[3] & 127) / 10.0f; if (d[3] & 128) e.temp = -e.temp;
  } else {
    e.type = "DHT22"; e.hum = (d[0] << 8 | d[1]) / 10.0f;
    e.temp = ((d[2] & 127) << 8 | d[3]) / 10.0f; if (d[2] & 128) e.temp = -e.temp;
  }
  e.ok = e.hum <= 100 && e.temp > -40 && e.temp < 80;
  return e;
}
static bool dhtPresent() {                         // DHT11/22 answers about 80 us low, 80 us high
  pinMode(14, INPUT_PULLUP); delay(2); if (!digitalRead(14)) return false;
  pinMode(14, OUTPUT); digitalWrite(14, LOW); delay(20);
  pinMode(14, INPUT_PULLUP); delayMicroseconds(10);
  return pulseIn(14, LOW, 1000) > 40;
}
static void testPart(const char *item) {
  i2s_driver_uninstall(I2S_NUM_0);
  Wire.end(); Wire1.end(); for (auto &m : mpus) m.ok = false;
  for (int p : {6, 7, 15, 14}) pinMode(p, INPUT);
  leds(0, 0); ledcWriteTone(0, 0); delay(800);
  int off = railMv(), on = 0; String extra;
  if (!strcmp(item, "green") || !strcmp(item, "red")) {
    leds(item[0] == 'g', item[0] == 'r'); delay(2000); on = railMv(); delay(2000);
  } else if (!strcmp(item, "buzzer")) {
    ledcWriteTone(0, 2500); delay(400); on = railMv(); ledcWriteTone(0, 0); delay(300); beep(2, 300);
  } else if (!strcmp(item, "temp")) {
    bool ow = oneWirePresent(); delay(1200); bool dht = dhtPresent(); on = railMv();
    extra = String(",\"ds18b20\":") + ow + ",\"dht\":" + dht;
  } else if (!strcmp(item, "mic")) {
    micInit(); delay(500); on = railMv(); micLevel(); float a = micLevel();
    extra = ",\"mic_db\":" + num(a, 1);
    i2s_driver_uninstall(I2S_NUM_0);
  }
  leds(0, 0);
  String j = String("{\"item\":\"") + item + "\",\"rail_off\":" + off + ",\"rail_on\":" + on + extra + "}";
  esp_mqtt_client_publish(mq, T "motor_node/test", j.c_str(), 0, 1, 0);
  for (int p : {6, 7, 15, 14}) pinMode(p, INPUT);
  micInit(); startSensors();
}

// Extra features for the machine-learning comparison: RMS of each axis, and RMS inside five
// frequency bands. 30-70 Hz holds the rotation speed at 15 % throttle (about 47 Hz),
// the next bands hold 2x, 3x and above.
static String mlFeatures(int s, float fs) {
  const float edge[6] = {6, 30, 70, 130, 170, 250};
  String j = ",\"axis\":[";
  for (int a = 0; a < 3; a++) j += String(a ? "," : "") + num(sqrt(varAxis[s][a] / 8), 4);
  j += "],\"bands\":[";
  for (int b = 0; b < 5; b++) {
    double e = 0;
    for (int k = 1; k < N / 2; k++) { float f = k * fs / N; if (f >= edge[b] && f < edge[b + 1]) e += power_[s][k]; }
    j += String(b ? "," : "") + num(sqrt(e * 2 / (0.375 * N * N) / 8), 4);     // 0.375 = Hann window power
  }
  return j + "]";
}

// Live graph on the dashboard: vibration of the 4 sensors (g) and sound. Not used for decisions.
static void sendVib(const float *v, float mic) {
  String j = "{\"v\":[";
  for (int s = 0; s < 4; s++) j += String(s ? "," : "") + (mpus[s].ok ? num(v[s], 4) : String("null"));
  j += "],\"mic\":" + num(mic, 1) + "}";
  esp_mqtt_client_publish(mq, T "motor_node/vib", j.c_str(), 0, 0, 0);
}
static void liveVib() {                            // 64 samples, about 0.13 s
  sampleBlock(64);
  float v[4];
  for (int s = 0; s < 4; s++) {
    double var = 0;
    for (int a = 0; a < 3; a++) {
      float mean = 0; for (int i = 0; i < 64; i++) mean += smp[s][a][i] / 64;
      for (int i = 0; i < 64; i++) var += (smp[s][a][i] - mean) * (smp[s][a][i] - mean) / 64;
    }
    v[s] = sqrt(var);
  }
  sendVib(v, micLevel());
}

// ------------------------------------------------------------- one test
static void runTest() {
  const int BLOCKS = 8;                            // 8 x 256 samples, about 4 s
  leds(1, 1); beep(1, 60);
  memset(power_, 0, sizeof(power_)); memset(varSum, 0, sizeof(varSum)); memset(varAxis, 0, sizeof(varAxis));
  double mic = 0; int micN = 0; float fs = 0;
  i2s_zero_dma_buffer(I2S_NUM_0); memset(micPow, 0, sizeof(micPow)); micBlocks = 0;
  // Recording mode: keep the raw samples in memory and send them after the result, so sending
  // never disturbs the sampling. Layout of one message: block, blocks, fs x 10 (2 bytes, little
  // endian), then 256 x 4 sensors x 3 axes as int16 (1 g = 4096).
  const int RAW = 4 + N * 24;
  uint8_t *raw = rawOn ? (uint8_t *)malloc(RAW * BLOCKS) : nullptr;
  if (rawOn && !raw) Serial.println("# no memory for the raw samples");
  for (int b = 0; b < BLOCKS; b++) {
    double before[4]; memcpy(before, varSum, sizeof(before));
    sampleBlock(); addFeatures(); fs += fsReal / BLOCKS;
    if (raw) {
      uint8_t *p = raw + b * RAW; uint16_t f10 = fsReal * 10; p[0] = b; p[1] = BLOCKS; memcpy(p + 2, &f10, 2);
      int16_t *q = (int16_t *)(p + 4);
      for (int i = 0; i < N; i++) for (int s = 0; s < 4; s++) for (int a = 0; a < 3; a++) *q++ = lroundf(smp[s][a][i] * 4096);
    }
    float m = micLevel(); if (!isnan(m)) { mic += m; micN++; }
    float v[4]; for (int s = 0; s < 4; s++) v[s] = sqrt(varSum[s] - before[s]);
    sendVib(v, m);
  }
  float micDb = micN ? mic / micN : NAN;
  String j = String("{\"phase\":\"") + phase + "\",\"motors\":{"; bool first = true;
  for (int s = 0; s < 4; s++) {
    if (!mpus[s].ok) continue;                     // a missing sensor is NOT sent: fog says NOT READY
    int best = 3;                                  // skip bins below ~6 Hz (frame movement)
    for (int k = 3; k < N / 2; k++) if (power_[s][k] > power_[s][best]) best = k;
    j += String(first ? "" : ",") + "\"" + mpus[s].motor + "\":{\"rms\":" + num(sqrt(varSum[s] / BLOCKS), 4) +
         ",\"peak_hz\":" + num(best * fs / N, 1) + ",\"mic_db\":" + num(micDb, 1) + ",\"i2c_err\":" + mpus[s].err + mlFeatures(s, fs) + "}";
    first = false;
  }
  // raw_bytes = what the raw samples would have cost (4 sensors x 3 axes x 2 bytes)
  j += "},\"mic_bands\":[";                         // dBFS per band
  for (int b = 0; b < 4; b++) j += String(b ? "," : "") + num(micBlocks && micPow[b] > 0 ? 10 * log10(micPow[b] / micBlocks) : NAN, 1);
  j += "],\"fs_hz\":" + num(fs, 1) + ",\"raw_bytes\":" + BLOCKS * N * 24 + "," + netInfo() + "}";
  esp_mqtt_client_publish(mq, T "motor_node/result", j.c_str(), 0, 1, 0);
  Serial.println(j);
  if (raw) {
    for (int b = 0; b < BLOCKS; b++) esp_mqtt_client_publish(mq, T "motor_node/raw", (const char *)raw + b * RAW, RAW, 0, 0);
    free(raw);
  }
}

// ----------------------------------------------------------------- main
void setup() {
  Serial.begin(115200);
  pinMode(PIN_GRN, OUTPUT); pinMode(PIN_RED, OUTPUT);
  ledcSetup(0, 2500, 8); ledcAttachPin(PIN_BUZ, 0);
  startupShow();                                   // also shows that LEDs and buzzer work
  startSensors(); micInit();
  telem2::publish = [](const char *topic, const String &j, int qos) {
    if (mqUp) esp_mqtt_client_publish(mq, topic, j.c_str(), 0, qos, 0);
  };
  telem2::begin();
  WiFi.mode(WIFI_STA); WiFi.setSleep(false); WiFi.setAutoReconnect(true);
  WiFi.begin(WIFI_SSID, WIFI_PASS);
  Serial.println("# connecting to Wi-Fi");
}

void loop() {
  static uint32_t tLive = 0, tBlink = 0, tSens = 0, tWifi = 0; static bool blink = false;
  if (!mq && WiFi.status() == WL_CONNECTED) {
    Serial.println("# Wi-Fi OK, ip " + WiFi.localIP().toString()); startMqtt();
  }
  if (WiFi.status() != WL_CONNECTED && millis() - tWifi > 10000) {
    tWifi = millis(); Serial.printf("# Wi-Fi status %d, retrying\n", WiFi.status()); WiFi.reconnect();
  }
  if (!mqUp) {
    if (millis() - tBlink > 300) { tBlink = millis(); blink = !blink; leds(0, blink); }
  } else {
    static bool greeted = false;                   // only once after power-on, not on every reconnect
    if (!greeted) { greeted = true; connectedSound(); }
    if (testItem[0]) { char it[12]; strcpy(it, testItem); testItem[0] = 0; testPart(it); }
    if (startReq) { startReq = false; runTest(); }
    if (newVerdict) { newVerdict = false; beep(verdict == 1 ? 1 : verdict == 2 ? 2 : 3, 120); }
    if (verdict == 2) { bool b = millis() / 400 % 2; leds(b, !b); }   // CAUTION: green and red in turn
    else leds(verdict == 1, verdict == 0);
    if (millis() - tLive > 2000) {
      tLive = millis(); int ok = sensorsOk();
      String j = "{\"sensors_ok\":" + String(ok) + ",\"sensors\":" + sensorList() + (ok ? "" : ",\"rail_mv\":" + String(railMv())) + ",\"mic_db\":" + num(micLevel(), 1) + "," + telem2::info() + "," + netInfo() + "}";
      esp_mqtt_client_publish(mq, T "motor_node/live", j.c_str(), 0, 0, 0);
    }
  }
  static uint32_t tVib = 0;
  if (mqUp && !startReq && sensorsOk() && millis() - tVib > 330) { tVib = millis(); liveVib(); }
  static uint32_t tEnv = 0;
  if (mqUp && !startReq && millis() - tEnv > 5000) {
    tEnv = millis(); Env e = dhtRead();
    if (e.ok) {
      String j = "{\"temp_c\":" + num(e.temp, 1) + ",\"humidity\":" + num(e.hum, 1) + ",\"sensor\":\"" + e.type + "\"}";
      esp_mqtt_client_publish(mq, T "motor_node/env", j.c_str(), 0, 0, 0);
    }
  }
  if (sensorsOk() < 4 && millis() - tSens > 3000) {     // retry missing sensors, beep when more appear
    tSens = millis(); int before = sensorsOk(); startSensors();
    if (sensorsOk() > before) beep(sensorsOk(), 80);
  }
  delay(5);
}
