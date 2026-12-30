// Screen rendering — layout and states in docs/UI.md.
#pragma once
#include <stdint.h>
#include "model.h"

namespace ui {

bool begin();                     // panel + backlight + zone canvas
void setBacklight(uint8_t duty);
void sleep();                     // backlight off + panel SLPIN (before deep sleep)

void colorTest();                 // DISPLAY_TEST=1: never returns
void drawBoot();                  // until the first snapshot arrives

// Redraw the given zones (Z_* bits). Each zone is composed off-screen and
// blitted in one go, so updates never flicker. `linkLost` greys everything out.
void render(const AppState &st, uint16_t zones, bool linkLost);

}  // namespace ui
