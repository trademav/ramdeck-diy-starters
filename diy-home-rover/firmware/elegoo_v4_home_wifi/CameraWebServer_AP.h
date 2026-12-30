#ifndef _CameraWebServer_AP_H
#define _CameraWebServer_AP_H

#include "esp_camera.h"
#include <WiFi.h>

class CameraWebServer_AP {
 public:
  void CameraWebServer_AP_Init(void);
  bool isStaConnected() const { return sta_connected; }
  String wifi_name;
  String active_ip;

 private:
  bool sta_connected = false;
  const char *ap_prefix = "ELEGOO-";
  const char *ap_password = "";
};

#endif
