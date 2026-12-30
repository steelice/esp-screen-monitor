// Wi-Fi link (docs/TRANSPORTS.md §2.2): station on up to WIFI_MAX_NETS saved
// networks, mDNS work-monitor-XXXX.local + _wmon._tcp, one TCP client on
// WIFI_PORT speaking the same JSON lines as USB. Snapshots need an HMAC
// `auth` first (pairkey.h). Only in the e32r32p-wifi build (WM_WIFI=1).
#pragma once
#include <stddef.h>
#include "model.h"
#include "protocol.h"

namespace wifilink {

// Loads saved networks from NVS (the hello reports them). `run` = this boot's
// radio is Wi-Fi (radio.h); the radio also stays off without saved networks.
void begin(AppState &st, bool run);

// Housekeeping (events, network rotation, RSSI) + line assembly from the TCP
// client. True when a complete line is ready; `ctx` is that client's context.
bool poll(char *&line, size_t &len, AppState &st, LinkCtx *&ctx);

void drop();  // close the current client (bad auth)
void stop();  // before deep sleep: client closed, mDNS/server down, radio off

// USB commands. addNetwork returns nullptr or a short error; it also sets the
// pairing key (pairkey.h) and makes the network the first one tried at boot
// (a BLE boot only saves it: `cmd radio` switches). forget erases the
// networks and the key.
const char *addNetwork(const char *ssid, const char *psk, const char *token, AppState &st);
void forget(AppState &st);

}  // namespace wifilink
