#include "config.h"
#if WM_WIFI || WM_BLE
#include "pairkey.h"
#include <Arduino.h>
#include <Preferences.h>
#include <esp_mac.h>
#include <mbedtls/md.h>
#include <string.h>

namespace pairkey {

// Same NVS slot as the first Wi-Fi-only firmware ("wmnet"/"tok"): boards
// paired back then keep their key across builds.
static const char *NS = "wmnet";
static char token[65] = "";
static char host[24] = "";

void begin() {
  uint8_t mac[6];
  esp_read_mac(mac, ESP_MAC_WIFI_STA);  // efuse-derived: same name with or without Wi-Fi
  snprintf(host, sizeof(host), "work-monitor-%02x%02x", mac[4], mac[5]);
  Preferences p;
  p.begin(NS, false);  // read-write creates the namespace: no NOT_FOUND log on a fresh board
  if (p.isKey("tok")) p.getString("tok", token, sizeof(token));  // absent key would log an error
  p.end();
}

const char *name() { return host; }

bool has() { return token[0] != '\0'; }

const char *set(const char *tok) {
  size_t lt = strlen(tok);
  if (lt < 16 || lt > 64) return "bad token";
  if (strcmp(tok, token) == 0) return nullptr;  // re-pairing with the same key: no flash write
  strlcpy(token, tok, sizeof(token));
  Preferences p;
  p.begin(NS, false);
  p.putString("tok", token);
  p.end();
  return nullptr;
}

void clear() {
  token[0] = '\0';
  Preferences p;
  p.begin(NS, false);
  if (p.isKey("tok")) p.remove("tok");
  p.end();
}

void newNonce(char *out, size_t cap) {
  snprintf(out, cap, "%08lx%08lx", (unsigned long)esp_random(), (unsigned long)esp_random());
}

bool check(const char *nonce, const char *mac) {
  if (!token[0] || strlen(mac) != 64) return false;
  uint8_t out[32];
  if (mbedtls_md_hmac(mbedtls_md_info_from_type(MBEDTLS_MD_SHA256), (const uint8_t *)token, strlen(token),
                      (const uint8_t *)nonce, strlen(nonce), out) != 0)
    return false;
  char hex[65];
  for (int i = 0; i < 32; i++) snprintf(hex + 2 * i, 3, "%02x", out[i]);
  uint8_t diff = 0;  // constant time
  for (int i = 0; i < 64; i++) diff |= (uint8_t)(hex[i] ^ mac[i]);
  return diff == 0;
}

}  // namespace pairkey
#endif  // WM_WIFI || WM_BLE
