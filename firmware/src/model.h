// In-memory model of the last snapshot (docs/PROTOCOL.md §4) plus link/clock
// bookkeeping. Fixed-size strings: no heap churn, predictable memory.
//
// Each sub-struct maps to one screen zone (docs/UI.md §2). protocol.cpp
// memsets a fresh copy, fills it and memcmp's it against the current one, so
// only zones whose data actually changed get redrawn.
#pragma once
#include <stdint.h>

enum class Activity : uint8_t { Unknown, Off, Idle, Working, Waiting };

// Where a line came from (replies go back the same way) and which link the
// last snapshot used (header glyph).
enum class LinkKind : uint8_t { Usb, Wifi, Ble };

// Screen zones, used as dirty bits.
enum : uint16_t {
  Z_HEADER   = 1 << 0,  // Z0: link + battery, Slack warning, next meeting
  Z_CLAUDE   = 1 << 1,  // Z1: traffic light + focus session
  Z_SESSIONS = 1 << 2,  // Z2: other sessions + account label
  Z_LIMITS   = 1 << 3,  // Z3: 5h / 7d bars
  Z_PRHEAD   = 1 << 4,  // Z4: PR header + freshness
  Z_PRCOUNT  = 1 << 5,  // Z5: counters
  Z_PRLIST   = 1 << 6,  // Z6: top-3 rows
  Z_ALL      = 0x7F,
  Z_TICKING  = Z_HEADER | Z_CLAUDE | Z_LIMITS | Z_PRHEAD | Z_PRLIST,  // contain clocks/ages
};

struct FocusState {           // Z1
  bool present;               // `claude` object present at all
  Activity light;
  bool hasFocus;
  char project[25];
  Activity activity;
  char detail[65];
  uint32_t since;
  char model[25];
  int16_t ctx;                // -1 = unknown
  float cost;                 // <0 = unknown
};

struct SessionChip {
  char project[25];
  Activity activity;
};

struct ChipsState {           // Z2
  SessionChip items[3];
  uint8_t n;
  uint8_t more;
  char acct[9];               // limits account label, "" = single account
};

struct Limit {
  bool known;                 // false -> "--"
  float pct;
  uint32_t reset;             // unix time; 0 = unknown
};

struct LimitsState {          // Z3
  bool known;
  Limit h5, d7;
};

struct ClaudeState {
  FocusState focus;
  ChipsState chips;
  LimitsState limits;
};

struct PrItem {
  char repo[21];
  uint32_t num;
  char title[81];
  uint32_t upd;               // unix time of the PR's last update (age = now - upd)
  bool draft;
};

struct PrHead {               // Z4
  bool present;               // false -> "not configured"
  bool ok;
  uint32_t at;                // last successful poll, 0 = never
  char err[8];
};

struct PrCounts {             // Z5
  int16_t mine, review;       // -1 = unknown
  int16_t ready;              // of mine: approved and mergeable; 0 = none / not sent
};

struct PrRows {               // Z6
  PrItem mine[3];
  uint8_t nMine;
  PrItem review[3];
  uint8_t nReview;
};

struct PrState {
  PrHead head;
  PrCounts counts;
  PrRows rows;
};

struct HeaderState {          // Z0 (the NO LINK / NO HOST tag comes from LinkStats)
  bool cal;                   // a meeting to count down to
  char calTitle[41];
  uint32_t calStart, calEnd;  // unix time; the device computes the countdown
  int16_t slack;              // Slack Dock badge (DMs + mentions), 0 = no warning
};

// Host-provided wall clock (no Wi-Fi/NTP on the device; ARCHITECTURE.md §4.5).
struct HostClock {
  bool valid;
  uint32_t epoch;             // "now" from the last snapshot
  int32_t tz;                 // local offset, seconds
  uint32_t atMs;              // millis() when epoch was received
  uint32_t now(uint32_t ms) const { return valid ? epoch + (ms - atMs) / 1000 : 0; }
};

// Device-local Wi-Fi status (not from the host; never memcmp'd as a zone).
struct NetState {
  bool built;                 // firmware has Wi-Fi (e32r32p-wifi)
  uint8_t nets;               // saved networks
  bool up;                    // associated + has an IP
  char ssid[33];
  char ip[16];
  char host[24];              // mDNS name without ".local"
  int8_t rssi;
  uint32_t ipMs;              // millis() at the first IP since boot (diagnostics)
};

// Device-local Bluetooth LE status (link_ble.cpp; never memcmp'd as a zone).
struct BleState {
  bool built;                 // firmware has BLE (e32r32p-ble, e32r32p-wifi-ble)
  bool conn;                  // a central is connected (not necessarily authed)
};

// Device-local battery / cable status (power.cpp; never memcmp'd as a zone).
struct PowerState {
  uint16_t mv;                // smoothed battery voltage, 0 = not measured yet
  int8_t pct;                 // what the header shows (with hysteresis), -1 = unknown
  bool usb;                   // the USB bridge is powered: a cable is in (charging)
};

struct LinkStats {
  uint32_t lines, snapshots, parseErrors, tooLong;
  uint32_t lastSeq;
  uint32_t lastStateMs;       // millis() of last good snapshot, 0 = never
  uint32_t lastApplyMs;       // parse+render time of the last snapshot
  LinkKind via;               // link of the last snapshot (header glyph)
};

struct AppState {
  uint32_t boots;             // NVS boot counter: reveals resets on port open
  HostClock clock;
  LinkStats link;
  NetState net;
  BleState ble;
  PowerState pwr;
  HeaderState hdr;
  ClaudeState claude;
  PrState prs;
};
