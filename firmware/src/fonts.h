// u8g2 fonts (data from the U8g2 library, drawn by Arduino_GFX). Roles: docs/UI.md §5.
#pragma once
#include <stdint.h>

extern const uint8_t *const F_SMALL;    // 6x13, Latin + Cyrillic: details, rows, meta
extern const uint8_t *const F_SMALL_B;  // 6x13 bold, Latin + Cyrillic: header, labels
extern const uint8_t *const F_MED;      // 9x15, Latin + Cyrillic: project name
extern const uint8_t *const F_PCT;      // 7x14 bold, ASCII: limit percentages
extern const uint8_t *const F_STATUS;   // Helvetica Bold 18, ASCII: status word
extern const uint8_t *const F_BIG;      // Logisoso 28, digits: PR counters
