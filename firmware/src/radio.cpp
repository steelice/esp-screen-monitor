#include "config.h"
#if WM_WIFI || WM_BLE
#include "radio.h"
#include <Arduino.h>
#include <Preferences.h>
#include <esp_bt.h>
#include <nvs.h>
#include <string.h>

namespace radio {

static uint32_t restartAt = 0;  // 0 = none pending

static bool parse(const char *s, Mode &m) {
  if (!strcmp(s, "wifi")) m = Mode::Wifi;
  else if (!strcmp(s, "ble")) m = Mode::Ble;
  else return false;
  return true;
}

const char *name(Mode m) { return m == Mode::Ble ? "ble" : "wifi"; }

#if WM_WIFI && WM_BLE
// Read once, first thing in setup() (radio::begin).
static Mode load() {
  uint8_t v = 0xff, nets = 0;
  nvs_handle_t h;
  if (nvs_open("wmnet", NVS_READONLY, &h) == ESP_OK) {  // shared with link_wifi + pairkey
    nvs_get_u8(h, "radio", &v);
    nvs_get_u8(h, "n", &nets);
    nvs_close(h);
  }
  if (v == (uint8_t)Mode::Wifi || v == (uint8_t)Mode::Ble) return (Mode)v;
  return nets ? Mode::Wifi : Mode::Ble;  // never chosen: Wi-Fi once a network is saved
}

Mode mode() {
  static bool loaded = false;
  static Mode m = Mode::Wifi;
  if (!loaded) {
    m = load();
    loaded = true;
  }
  return m;
}

// The core frees Bluetooth memory at boot by itself unless a BLE library is
// linked (NimBLE is), and then per mode (classic, BLE): the controller's own
// .bss/.data only go with a single BTDM release (measured: +40 KB). So the
// core keeps its hands off, and begin() does the one call on a Wi-Fi boot.
// Once freed, BT can't start until a restart — hence switching restarts.
extern "C" bool bleInUse(void) { return true; }
extern "C" bool btClassicInUse(void) { return true; }

uint32_t begin() {
  if (mode() != Mode::Wifi) return 0;  // NimBLE frees the classic part itself
  uint32_t before = ESP.getFreeHeap();
  if (esp_bt_mem_release(ESP_BT_MODE_BTDM) != ESP_OK) return 0;
  return ESP.getFreeHeap() - before;
}

const char *request(const char *s) {
  Mode m;
  if (!parse(s, m)) return "bad mode";
  if (m == mode()) return nullptr;  // already
  Preferences p;
  p.begin("wmnet", false);
  p.putUChar("radio", (uint8_t)m);
  p.end();
  restartAt = millis() + RADIO_RESTART_MS;
  if (!restartAt) restartAt = 1;
  return nullptr;
}

#else  // one radio built in
uint32_t begin() { return 0; }  // e32r32p-wifi: no BLE library, the core already freed it all
Mode mode() { return WM_BLE ? Mode::Ble : Mode::Wifi; }

const char *request(const char *s) {
  Mode m;
  if (!parse(s, m)) return "bad mode";
  return m == mode() ? nullptr : (WM_BLE ? "no wifi in this build" : "no bluetooth in this build");
}
#endif

bool restartDue() { return restartAt && (int32_t)(millis() - restartAt) >= 0; }

}  // namespace radio
#endif  // WM_WIFI || WM_BLE
