// Battery level and cable detection. Device-local: works with no host at all
// (the header keeps showing the battery under NO LINK).
#pragma once
#include "model.h"

namespace power {

void begin(AppState &st);  // after Serial.begin(): it re-pulls the RX pad
bool poll(AppState &st);   // cheap between bursts; true when the header must redraw

}  // namespace power
