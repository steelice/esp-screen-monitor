// Bluetooth LE link (docs/TRANSPORTS.md §2.3): GATT peripheral named like the
// mDNS host (work-monitor-xxxx), one central at a time. The host writes JSON
// lines to RX in MTU-sized pieces; the board's lines come back as TX
// notifications, also in pieces. Same lines and HMAC `auth` as Wi-Fi.
// Only in builds with WM_BLE=1.
#pragma once
#include <stddef.h>
#include "model.h"
#include "protocol.h"

namespace blelink {

void begin(AppState &st);  // NimBLE up, advertising; only on a BLE boot (radio.h)

// Connection events + line assembly. True when a complete line is ready;
// `ctx` is the central's context.
bool poll(char *&line, size_t &len, AppState &st, LinkCtx *&ctx);

void drop();  // disconnect the central (bad auth, silent too long)
void stop();  // before deep sleep: disconnect, stop advertising

}  // namespace blelink
