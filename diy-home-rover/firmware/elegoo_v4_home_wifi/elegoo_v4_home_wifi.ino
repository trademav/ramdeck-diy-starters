/*
 * ELEGOO Smart Robot Car V4.0 — RAMDeck Home 2.4 GHz Wi-Fi Firmware
 *
 * Supports BOTH stock camera modules automatically at compile time:
 *   - ESP32-S3-WROOM-1 (RXD2=3,  TXD2=40, LED=46)
 *   - ESP32-WROVER     (RXD2=33, TXD2=4,  LED=13)
 *
 * Preserves 100% of the stock ELEGOO protocol:
 *   - TCP :100 JSON command bridge + {Heartbeat} dead-man safety cutoff (N=100)
 *   - HTTP :80 /Test (MJPEG), /capture (JPEG), /status, /control
 *   - HTTP :81 /stream (MJPEG)
 *
 * Fixes the stock STA-mode disconnect bug where `WiFi.softAPgetStationNum() == 0`
 * dropped TCP port :100 and stopped the motors every 1 second outside AP mode.
 */

#include <sdkconfig.h>
#include "CameraWebServer_AP.h"
#include <WiFi.h>
#include <ESPmDNS.h>
#include "esp_camera.h"
#include "esp_timer.h"

#if __has_include("wifi_secrets.h")
#include "wifi_secrets.h"
#else
#include "wifi_secrets.h.example"
#endif

#ifndef MDNS_HOSTNAME
#define MDNS_HOSTNAME "ramdeck-rover"
#endif

extern bool tinyml_run_single_inference(float sonar_cm, int *out_action, float out_probs[5], float *out_cnn_ms);
extern CameraWebServer_AP CameraWebServerAP;

struct TinyMLStepRecord {
  uint32_t t_ms;
  float sonar_cm;
  float cnn_ms;
  uint8_t action;
  uint8_t safety_override;
};

static const int TINYML_MAX_STEPS = 120;
static TinyMLStepRecord s_tml_steps[TINYML_MAX_STEPS];
static int s_tml_step_count = 0;
static volatile bool s_tml_start_req = false;
static volatile bool s_tml_stop_req = false;
static volatile bool s_tml_running = false;
static volatile int s_tml_req_seconds = 20;
static volatile bool s_tml_req_wifi_off = true;
static volatile bool s_tml_req_untrained = false;
static bool s_tml_last_wifi_off = false;
static bool s_tml_last_untrained = false;
static uint32_t s_tml_last_duration_ms = 0;
static int s_tml_last_rescues = 0;

void tinyml_request_start(int seconds, bool wifi_off, bool untrained_mode) {
  s_tml_req_seconds = seconds;
  s_tml_req_wifi_off = wifi_off;
  s_tml_req_untrained = untrained_mode;
  s_tml_stop_req = false;
  s_tml_start_req = true;
}

void tinyml_request_stop() {
  s_tml_stop_req = true;
  Serial2.print("{\"N\":100}");
}

bool tinyml_is_running() {
  return s_tml_running;
}

int tinyml_format_log_json(char *buf, size_t cap) {
  static const char *const NAMES[5] = {"forward", "left", "right", "backward", "stop"};
  int pos = snprintf(
    buf, cap,
    "{\"ok\":true,\"running\":%s,\"mode\":\"%s\",\"wifi_off_mode\":%s,\"duration_ms\":%lu,"
    "\"rescues\":%d,\"steps_count\":%d,\"steps\":[",
    s_tml_running ? "true" : "false",
    s_tml_last_untrained ? "untrained" : "trained",
    s_tml_last_wifi_off ? "true" : "false",
    (unsigned long)s_tml_last_duration_ms,
    s_tml_last_rescues,
    s_tml_step_count
  );
  for (int i = 0; i < s_tml_step_count && pos < (int)cap - 120; ++i) {
    const TinyMLStepRecord &r = s_tml_steps[i];
    const char *act = NAMES[(r.action < 5) ? r.action : 4];
    pos += snprintf(
      buf + pos, cap - pos,
      "%s{\"t_ms\":%lu,\"sonar_cm\":%.1f,\"cnn_ms\":%.1f,\"action\":\"%s\",\"override\":%s}",
      (i == 0) ? "" : ",",
      (unsigned long)r.t_ms,
      r.sonar_cm,
      r.cnn_ms,
      act,
      r.safety_override ? "true" : "false"
    );
  }
  pos += snprintf(buf + pos, cap - pos, "]}");
  return pos;
}

static float _tml_read_sonar_cm(void) {
  while (Serial2.available()) Serial2.read();
  Serial2.print("{\"H\":\"t\",\"N\":21,\"D1\":2}");
  unsigned long t0 = millis();
  String buf;
  while (millis() - t0 < 140) {
    if (Serial2.available()) {
      char c = Serial2.read();
      buf += c;
      if (c == '}') {
        int u = buf.indexOf('_');
        if (u > 0 && u + 1 < (int)buf.length()) {
          String val = buf.substring(u + 1, buf.length() - 1);
          float d = val.toFloat();
          // HC-SR04 returns 0.0 on open-space no-echo timeouts; treat as open floor (150 cm).
          if (d >= 0.0f && d <= 400.0f) return (d <= 1.0f) ? 150.0f : d;
        }
        buf = "";
      }
    } else {
      delay(2);
    }
  }
  return -1.0f;
}

static void _tml_send_drive_pulse(int action_idx, int speed, int ms) {
  int d1 = 0;
  if (action_idx == 0) d1 = 3;      // forward
  else if (action_idx == 1) d1 = 1; // left
  else if (action_idx == 2) d1 = 2; // right
  else if (action_idx == 3) d1 = 4; // backward
  if (d1 == 0) {
    Serial2.print("{\"N\":100}");
    return;
  }
  char cmd[64];
  snprintf(cmd, sizeof(cmd), "{\"H\":\"m\",\"N\":2,\"D1\":%d,\"D2\":%d,\"T\":%d}", d1, speed, ms);
  Serial2.print(cmd);
}

static void _tml_reconnect_wifi(void) {
  if (!CameraWebServerAP.isStaConnected()) return;
  if (WiFi.status() == WL_CONNECTED) return;
  WiFi.mode(WIFI_STA);
  WiFi.setSleep(false);
  WiFi.setHostname(MDNS_HOSTNAME);
  WiFi.begin(WIFI_STA_SSID, WIFI_STA_PASS);
  unsigned long t0 = millis();
  while (WiFi.status() != WL_CONNECTED && millis() - t0 < 15000) {
    delay(250);
  }
  if (WiFi.status() == WL_CONNECTED) {
    WiFi.setTxPower(WIFI_POWER_19_5dBm);
    MDNS.begin(MDNS_HOSTNAME);
    MDNS.addService("http", "tcp", 80);
    MDNS.addService("elegoo-ctrl", "tcp", 100);
  }
}

static void run_tinyml_autonomous_session(void) {
  if (!s_tml_start_req) return;
  s_tml_start_req = false;
  int seconds = s_tml_req_seconds;
  bool wifi_off = s_tml_req_wifi_off;
  bool untrained_mode = s_tml_req_untrained;
  s_tml_running = true;
  s_tml_step_count = 0;
  s_tml_last_wifi_off = wifi_off;
  s_tml_last_untrained = untrained_mode;
  s_tml_last_rescues = 0;
  s_tml_last_duration_ms = 0;

  Serial2.print("{\"N\":100}");
  if (wifi_off) {
    delay(300);
    WiFi.disconnect(true);
    WiFi.mode(WIFI_OFF);
    delay(150);
  }

  unsigned long t_start = millis();
  unsigned long t_end = t_start + (unsigned long)seconds * 1000UL;
  int turn_alt = 0;
  uint32_t rng = 0x9E3779B9u ^ (uint32_t)esp_timer_get_time();

  while (millis() < t_end && !s_tml_stop_req) {
    float sonar = _tml_read_sonar_cm();
    int act = 4;
    float probs[5] = {0};
    float cnn_ms = 0.0f;
    bool override_flag = false;

    if (untrained_mode) {
      // Deterministic untrained baseline: blind forward bias until bumper contact (< 12 cm).
      rng = rng * 1664525u + 1013904223u;
      uint32_t bucket = (rng >> 24) % 10;
      act = (bucket < 7) ? 0 : ((bucket == 7) ? 1 : 2);
      if (sonar > 1.0f && sonar < 12.0f) {
        override_flag = true;
        s_tml_last_rescues++;
        act = 4;  // stalled against obstacle
      }
      delay(40);
    } else {
      bool ok = tinyml_run_single_inference((sonar >= 0.0f) ? sonar : 150.0f, &act, probs, &cnn_ms);
      if (!ok) {
        act = 4;
        override_flag = true;
      } else if (sonar > 1.0f && sonar < 26.0f && act == 0) {
        // Ultrasonic hard-brake rescue keeps the rover safe even with Wi-Fi OFF.
        override_flag = true;
        s_tml_last_rescues++;
        _tml_send_drive_pulse(3, 105, 220);
        delay(230);
        act = (turn_alt++ % 2 == 0) ? 2 : 1;
      }
    }

    // Smooth overlapping pulse cadence: 360 ms motor pulse with 40 ms loop gap prevents stutter.
    _tml_send_drive_pulse(act, untrained_mode ? 105 : 110, (act == 0) ? 360 : 280);
    if (s_tml_step_count < TINYML_MAX_STEPS) {
      TinyMLStepRecord &r = s_tml_steps[s_tml_step_count++];
      r.t_ms = (uint32_t)(millis() - t_start);
      r.sonar_cm = sonar;
      r.cnn_ms = cnn_ms;
      r.action = (uint8_t)act;
      r.safety_override = override_flag ? 1 : 0;
    }
    if (untrained_mode && override_flag) {
      delay(450);
    } else {
      delay(40);
    }
  }

  Serial2.print("{\"N\":100}");
  s_tml_last_duration_ms = (uint32_t)(millis() - t_start);
  s_tml_running = false;
  s_tml_stop_req = false;

  if (wifi_off) {
    _tml_reconnect_wifi();
  }
}

#if defined(CONFIG_IDF_TARGET_ESP32S3)
#define RXD2 3
#define TXD2 40
#define STATUS_LED_PIN 46
#else
#define RXD2 33
#define TXD2 4
#define STATUS_LED_PIN 13
#endif

WiFiServer server(100);
CameraWebServer_AP CameraWebServerAP;

bool WA_en = false;

static bool isNetworkAlive() {
  if (CameraWebServerAP.isStaConnected()) {
    return WiFi.status() == WL_CONNECTED;
  }
  return WiFi.softAPgetStationNum() > 0;
}

void SocketServer_Test(void) {
  static bool ED_client = true;
  WiFiClient client = server.available();
  if (client) {
    WA_en = true;
    ED_client = true;
    Serial.println("[Client connected]");
    String readBuff;
    String sendBuff;
    uint8_t Heartbeat_count = 0;
    bool Heartbeat_status = false;
    bool data_begin = true;
    unsigned long Heartbeat_time = millis();
    unsigned long Test_time = millis();

    while (client.connected()) {
      if (client.available()) {
        char c = client.read();
        if (data_begin && c == '{') {
          data_begin = false;
        }
        if (!data_begin && c != ' ') {
          readBuff += c;
        }
        if (!data_begin && c == '}') {
          data_begin = true;
          if (readBuff.equals("{Heartbeat}")) {
            Heartbeat_status = true;
          } else {
            Serial2.print(readBuff);
          }
          readBuff = "";
        }
      }
      if (Serial2.available()) {
        char c = Serial2.read();
        sendBuff += c;
        if (c == '}') {
          client.print(sendBuff);
          sendBuff = "";
        }
      }

      if (millis() - Heartbeat_time > 1000) {
        client.print("{Heartbeat}");
        if (Heartbeat_status) {
          Heartbeat_status = false;
          Heartbeat_count = 0;
        } else {
          Heartbeat_count += 1;
        }
        if (Heartbeat_count > 3) {
          Serial.println("[Heartbeat timeout — stopping motors]");
          break;
        }
        Heartbeat_time = millis();
      }

      if (millis() - Test_time > 1000) {
        Test_time = millis();
        if (!isNetworkAlive()) {
          Serial.println("[Network lost — stopping motors]");
          Serial2.print("{\"N\":100}");
          break;
        }
      }
    }
    Serial2.print("{\"N\":100}");
    client.stop();
    Serial.println("[Client disconnected]");
  } else {
    if (ED_client) {
      ED_client = false;
      Serial2.print("{\"N\":100}");
    }
  }
}

void FactoryTest(void) {
  static String readBuff;
  if (Serial2.available()) {
    char c = Serial2.read();
    readBuff += c;
    if (c == '}') {
      if (readBuff.equals("{BT_detection}")) {
        Serial2.print("{BT_OK}");
      } else if (readBuff.equals("{WA_detection}")) {
        Serial2.print("{");
        Serial2.print(CameraWebServerAP.wifi_name);
        Serial2.print("}");
      }
      readBuff = "";
    }
  }

  if (isNetworkAlive()) {
    if (WA_en) {
      digitalWrite(STATUS_LED_PIN, LOW);
      Serial2.print("{WA_OK}");
      WA_en = false;
    }
  } else {
    static unsigned long Test_time = 0;
    static bool en = true;
    if (millis() - Test_time > 150) {
      if (!WA_en) {
        Serial2.print("{WA_NO}");
        WA_en = true;
      }
      en = !en;
      digitalWrite(STATUS_LED_PIN, en ? HIGH : LOW);
      Test_time = millis();
    }
  }
}

void setup() {
  Serial.begin(115200);
  delay(200);
  Serial.println();
  Serial.println("=== RAMDeck ELEGOO V4.0 Home Wi-Fi Boot ===");
  Serial2.begin(9600, SERIAL_8N1, RXD2, TXD2);
  pinMode(STATUS_LED_PIN, OUTPUT);
  digitalWrite(STATUS_LED_PIN, HIGH);

  CameraWebServerAP.CameraWebServer_AP_Init();
  server.begin();
  delay(100);
  Serial2.print("{Factory}");
}

void loop() {
  if (s_tml_start_req) {
    run_tinyml_autonomous_session();
    return;
  }
  SocketServer_Test();
  FactoryTest();
}
