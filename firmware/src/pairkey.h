// Pairing key shared by the wireless links (Wi-Fi TCP, BLE): set over USB,
// kept in NVS, proven by the agent as HMAC-SHA256(key, nonce) (TRANSPORTS.md §4).
// Only in builds with a radio (WM_WIFI or WM_BLE).
#pragma once
#include <stddef.h>

namespace pairkey {

void begin();              // loads the key from NVS
const char *name();        // "work-monitor-xxxx": mDNS host and BLE name
bool has();
const char *set(const char *token);  // nullptr or a short error; persists
void clear();
void newNonce(char *out, size_t cap);  // 16 hex chars
bool check(const char *nonce, const char *mac);  // HMAC hex matches?

}  // namespace pairkey
