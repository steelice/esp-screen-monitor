// Kept in its own translation unit so U8g2's headers never meet Arduino_GFX's.
// Including clib/u8g2.h also makes PlatformIO's LDF link the U8g2 library; the
// linker drops every font we don't reference. On ESP32 U8g2 puts fonts in
// plain .rodata, so Arduino_GFX can read them with ordinary loads.
#include <clib/u8g2.h>
#include "fonts.h"

const uint8_t *const F_SMALL   = u8g2_font_6x13_t_cyrillic;
const uint8_t *const F_SMALL_B = u8g2_font_6x13B_t_cyrillic;
const uint8_t *const F_MED     = u8g2_font_9x15_t_cyrillic;
const uint8_t *const F_PCT     = u8g2_font_7x14B_tr;
const uint8_t *const F_STATUS  = u8g2_font_helvB18_tr;
const uint8_t *const F_BIG     = u8g2_font_logisoso28_tn;
