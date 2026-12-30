// Tunables. Values mirror docs/SPEC.md, docs/PROTOCOL.md §6 and docs/UI.md.
#pragma once
#include <stdint.h>
#include <stddef.h>

#ifndef WM_FW_VERSION
#define WM_FW_VERSION "0.0.0-dev"
#endif
#ifndef WM_BOARD
#define WM_BOARD "e32r32p"
#endif
#define WM_PROTO 1

// ---- display ----
#ifndef SCR_W
#define SCR_W 240
#endif
#ifndef SCR_H
#define SCR_H 320
#endif
#ifndef DISPLAY_ROTATION
#define DISPLAY_ROTATION 0   // 0 = portrait, 2 = portrait upside down
#endif
#ifndef DISPLAY_TEST
#define DISPLAY_TEST 0       // 1 = color-fill loop instead of the app
#endif
#ifndef LCD_IPS
#define LCD_IPS true         // IPS ST7789 usually wants inversion; flip if colors are negative
#endif
constexpr uint32_t LCD_SPI_HZ = 40000000;

// ---- serial link ----
constexpr uint32_t SERIAL_BAUD   = 115200;
constexpr size_t   SERIAL_RX_BUF = 4096;  // default is 256 -> a snapshot would overflow
constexpr size_t   LINE_BUF_MAX  = 4096;  // incl. '\n' (PROTOCOL.md §1)

// ---- Wi-Fi link (docs/TRANSPORTS.md §2.2); compiled in by the e32r32p-wifi env ----
#ifndef WM_WIFI
#define WM_WIFI 0
#endif
constexpr uint16_t WIFI_PORT           = 7777;
constexpr uint8_t  WIFI_MAX_NETS       = 4;
constexpr uint32_t WIFI_TRY_MS         = 15UL * 1000;  // then try the next saved network
constexpr uint32_t WIFI_CLIENT_IDLE_MS = 60UL * 1000;  // agent keepalive is 10 s
constexpr uint32_t WIFI_RSSI_MS        = 10UL * 1000;
constexpr uint32_t WIFI_SWITCH_MS      = 300;          // abort the running attempt, then join another
constexpr uint8_t  WIFI_SWITCH_RETRIES = 10;           // join refused (driver busy): abort + ask again

// ---- radio choice (radio.cpp); e32r32p-wifi-ble runs one radio per boot ----
constexpr uint32_t RADIO_RESTART_MS = 300;  // cmd radio: reply, then restart into the other radio

// ---- Bluetooth LE link (docs/TRANSPORTS.md §2.3); e32r32p-ble / e32r32p-wifi-ble ----
#ifndef WM_BLE
#define WM_BLE 0
#endif
// GATT service: the host writes lines to RX, the board notifies its lines on TX.
#define BLE_SVC_UUID "dce30001-be63-4ca8-b3ef-969997b8a4a8"
#define BLE_RX_UUID  "dce30002-be63-4ca8-b3ef-969997b8a4a8"
#define BLE_TX_UUID  "dce30003-be63-4ca8-b3ef-969997b8a4a8"
constexpr uint16_t BLE_MTU            = 247;   // one notification ~ one short reply
constexpr size_t   BLE_RX_BUF         = 6144;  // NimBLE task -> loop(); covers a render pause
constexpr uint32_t BLE_CLIENT_IDLE_MS = 60UL * 1000;  // like Wi-Fi: agent keepalive is 10 s
constexpr uint32_t BLE_SUB_WAIT_MS    = 10UL * 1000;  // connected but never subscribed: drop it
constexpr uint32_t BLE_ADV_CHECK_MS   = 2000;   // nobody connected and not advertising: restart it
// Apple's accessory guidelines: 20 ms for the first 30 s, then one of their
// listed intervals. 200-300 ms was found by the Mac either at once or not
// within the helper's 6 s at all (beat against the Mac's scan windows).
constexpr uint16_t BLE_ADV_FAST       = 32;    // x0.625 ms = 20 ms, right after (re)start
constexpr uint32_t BLE_ADV_FAST_MS    = 30UL * 1000;
constexpr uint16_t BLE_ADV_SLOW       = 244;   // 152.5 ms (Apple-listed) after that; 211.25 took up to 5.8 s
constexpr int      BLE_NOTIFY_TRIES   = 40;    // x5 ms waiting for free buffers per chunk

// ---- battery / cable (power.cpp, HARDWARE.md §3) ----
constexpr uint32_t BAT_SAMPLE_MS = 2000;  // ADC burst period; EMA over ~8 bursts
#ifndef USB_SENSE
#define USB_SENSE 1  // cable = CH340 TXD idles high (RX pulled down); 0 = cable only when the link is USB
#endif

// ---- link watchdog (PROTOCOL.md §6) ----
constexpr uint32_t LINK_LOST_MS = 30UL * 1000;
constexpr uint32_t LINK_DIM_MS  = 10UL * 60 * 1000;

// ---- backlight / sleep (UI.md §6) ----
constexpr uint8_t  BL_FULL       = 255;
constexpr uint8_t  BL_BAT        = 102;  // 40 %: no cable
constexpr uint8_t  BL_DIM        = 26;   // NO LINK for 10 min
constexpr uint32_t SLEEP_HOLD_MS = 1000; // BOOT held this long -> deep sleep
constexpr uint32_t SLEEP_QUIET_MS = 100; // released this long before sleeping (bounce = instant wake)
constexpr uint32_t DEBOUNCE_MS   = 40;

#ifndef RGB_MIRROR
#define RGB_MIRROR 1  // onboard RGB LED mirrors the traffic light
#endif

// ---- palette, RGB565 (UI.md §4; carried over from claude-esp32bar) ----
constexpr uint16_t C_BG     = 0x0000;
constexpr uint16_t C_TRACK  = 0x2124;
constexpr uint16_t C_TEXT   = 0xE73C;
constexpr uint16_t C_DIM    = 0x8410;
constexpr uint16_t C_ACCENT = 0xD2A6;
constexpr uint16_t C_GREEN  = 0x2665;
constexpr uint16_t C_YELLOW = 0xE560;
constexpr uint16_t C_ORANGE = 0xFB60;
constexpr uint16_t C_RED    = 0xF9C6;
constexpr uint16_t C_LAMP_OFF_R = 0x3000;
constexpr uint16_t C_LAMP_OFF_Y = 0x3180;
constexpr uint16_t C_LAMP_OFF_G = 0x0180;
