// Which radio runs (docs/TRANSPORTS.md §1). The e32r32p-wifi-ble build has
// both but runs one per boot: the other one's memory stays in the heap
// (Wi-Fi + BLE at once left ~5 KB free in a busy network). The choice lives
// in NVS (wmnet/radio) and changes over USB (`cmd radio`) + a restart.
// Single-radio builds report their radio and refuse the other.
#pragma once
#include <stdint.h>
#include "config.h"

namespace radio {

enum class Mode : uint8_t { Wifi = 0, Ble = 1 };

// First thing in setup(): on a Wi-Fi boot of the two-radio build, hands the
// Bluetooth controller's memory to the heap. Returns the bytes gained.
uint32_t begin();

Mode mode();               // this boot's radio, fixed until the restart
const char *name(Mode m);  // "wifi" / "ble"

// cmd radio: nullptr or a short error. Another mode is saved, and
// restartDue() turns true a moment later, after the reply has gone out.
const char *request(const char *mode);
bool restartDue();

}  // namespace radio
