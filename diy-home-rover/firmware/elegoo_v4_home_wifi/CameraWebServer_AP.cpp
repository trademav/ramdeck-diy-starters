// Dual-board ELEGOO V4.0 Camera & Wi-Fi Initialization (ESP32-S3-WROOM-1 & ESP32-WROVER).
// Connects to home 2.4 GHz Wi-Fi (STA mode, power-save disabled, mDNS `ramdeck-rover.local`),
// and automatically falls back to stock `ELEGOO-XXXXXXXXXXXX` AP mode if unreachable.

#include <sdkconfig.h>
#include "CameraWebServer_AP.h"

#if defined(CONFIG_IDF_TARGET_ESP32S3)
#define CAMERA_MODEL_ESP32S3_EYE
#define CAMERA_MODEL_NAME "ESP32S3_EYE"
#else
#define CAMERA_MODEL_WROVER_KIT
#define CAMERA_MODEL_NAME "WROVER_KIT"
#endif

#include "camera_pins.h"
#include "esp_system.h"
#include <ESPmDNS.h>
#include <cstring>

#if __has_include("wifi_secrets.h")
#include "wifi_secrets.h"
#else
#include "wifi_secrets.h.example"
#endif

#ifndef MDNS_HOSTNAME
#define MDNS_HOSTNAME "ramdeck-rover"
#endif

void startCameraServer();
void setupLedFlash(int pin);

static bool hasValidStaConfig() {
  if (!WIFI_STA_SSID || std::strlen(WIFI_STA_SSID) == 0) {
    return false;
  }
  if (std::strcmp(WIFI_STA_SSID, "YOUR_24GHZ_WIFI_SSID") == 0) {
    return false;
  }
  return true;
}

void CameraWebServer_AP::CameraWebServer_AP_Init(void) {
  Serial.setDebugOutput(false);

  camera_config_t config = {};
  config.ledc_channel = LEDC_CHANNEL_0;
  config.ledc_timer = LEDC_TIMER_0;
  config.pin_d0 = Y2_GPIO_NUM;
  config.pin_d1 = Y3_GPIO_NUM;
  config.pin_d2 = Y4_GPIO_NUM;
  config.pin_d3 = Y5_GPIO_NUM;
  config.pin_d4 = Y6_GPIO_NUM;
  config.pin_d5 = Y7_GPIO_NUM;
  config.pin_d6 = Y8_GPIO_NUM;
  config.pin_d7 = Y9_GPIO_NUM;
  config.pin_xclk = XCLK_GPIO_NUM;
  config.pin_pclk = PCLK_GPIO_NUM;
  config.pin_vsync = VSYNC_GPIO_NUM;
  config.pin_href = HREF_GPIO_NUM;
  config.pin_sccb_sda = SIOD_GPIO_NUM;
  config.pin_sccb_scl = SIOC_GPIO_NUM;
  config.pin_pwdn = PWDN_GPIO_NUM;
  config.pin_reset = RESET_GPIO_NUM;
  config.xclk_freq_hz = 20000000;
  config.frame_size = FRAMESIZE_SVGA;
  config.pixel_format = PIXFORMAT_JPEG;
  config.grab_mode = CAMERA_GRAB_WHEN_EMPTY;
  config.fb_location = CAMERA_FB_IN_PSRAM;
  config.jpeg_quality = 10;
  config.fb_count = 2;

  if (psramFound()) {
    config.jpeg_quality = 10;
    config.fb_count = 2;
    config.grab_mode = CAMERA_GRAB_LATEST;
  } else {
    config.frame_size = FRAMESIZE_SVGA;
    config.fb_location = CAMERA_FB_IN_DRAM;
    config.fb_count = 1;
  }

  Serial.printf("[CAM] Model: %s (PCLK=%d VSYNC=%d HREF=%d SIOD=%d SIOC=%d)\n",
                CAMERA_MODEL_NAME, config.pin_pclk, config.pin_vsync,
                config.pin_href, config.pin_sccb_sda, config.pin_sccb_scl);

  esp_err_t err = esp_camera_init(&config);
  if (err != ESP_OK) {
    Serial.printf("[ERROR] Camera init failed: 0x%x\n", err);
    return;
  }

  sensor_t *s = esp_camera_sensor_get();
  if (s != nullptr) {
    if (s->id.PID == OV3660_PID) {
      s->set_vflip(s, 1);
      s->set_brightness(s, 1);
      s->set_saturation(s, -2);
    }
    s->set_framesize(s, FRAMESIZE_SVGA);
#if defined(CONFIG_IDF_TARGET_ESP32S3)
    s->set_vflip(s, 1);
    s->set_hmirror(s, 0);
#else
    s->set_vflip(s, 0);
    s->set_hmirror(s, 0);
#endif
  }

#if defined(LED_GPIO_NUM)
  setupLedFlash(LED_GPIO_NUM);
#endif

  uint64_t chipid = ESP.getEfuseMac();
  char hi[8], lo[12];
  sprintf(hi, "%04X", (uint16_t)(chipid >> 32));
  sprintf(lo, "%08X", (uint32_t)chipid);
  wifi_name = String(hi) + String(lo);
  String ap_ssid = String(ap_prefix) + wifi_name;

  WiFi.setSleep(false);  // Prevent Wi-Fi power-save ARP drops on 2.4 GHz routers

  sta_connected = false;
  if (hasValidStaConfig()) {
    Serial.printf("[WIFI] Connecting to 2.4 GHz network '%s'...\n", WIFI_STA_SSID);
    WiFi.mode(WIFI_STA);
    WiFi.setHostname(MDNS_HOSTNAME);
    WiFi.begin(WIFI_STA_SSID, WIFI_STA_PASS);
    unsigned long t0 = millis();
    while (WiFi.status() != WL_CONNECTED && (millis() - t0) < 15000) {
      delay(300);
      Serial.print(".");
    }
    Serial.println();
    if (WiFi.status() == WL_CONNECTED) {
      sta_connected = true;
      WiFi.setTxPower(WIFI_POWER_19_5dBm);
      active_ip = WiFi.localIP().toString();
      if (MDNS.begin(MDNS_HOSTNAME)) {
        MDNS.addService("http", "tcp", 80);
        MDNS.addService("elegoo-ctrl", "tcp", 100);
        Serial.printf("[MDNS] http://%s.local/\n", MDNS_HOSTNAME);
      }
      Serial.println("========================================");
      Serial.printf("[WIFI] STA CONNECTED! IP: %s\n", active_ip.c_str());
      Serial.printf("[WIFI] Hostname: %s.local\n", MDNS_HOSTNAME);
      Serial.printf("[WIFI] RSSI: %d dBm\n", WiFi.RSSI());
      Serial.println("========================================");
    } else {
      Serial.println("[WIFI] STA timed out after 15s — falling back to AP mode.");
      WiFi.disconnect(true);
      delay(200);
    }
  }

  if (!sta_connected) {
    WiFi.setTxPower(WIFI_POWER_19_5dBm);
    WiFi.mode(WIFI_AP);
    WiFi.softAP(ap_ssid.c_str(), ap_password, 9);
    active_ip = WiFi.softAPIP().toString();
    Serial.println("========================================");
    Serial.printf("[WIFI] AP FALLBACK: %s\n", ap_ssid.c_str());
    Serial.printf("[WIFI] IP: %s\n", active_ip.c_str());
    Serial.println("========================================");
  }

  startCameraServer();
  Serial.printf("Camera Ready! Stream: http://%s/Test | Control TCP: %s:100\n",
                active_ip.c_str(), active_ip.c_str());
}
