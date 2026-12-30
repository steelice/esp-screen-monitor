// Board: LCDwiki E32R32P — ESP32-32E + 3.2" ST7789P3 240x320 IPS.
// Source of truth for pins: docs/HARDWARE.md (from lcdwiki.com).
#pragma once
#include <Arduino.h>
#include <driver/gpio.h>
#include <driver/rtc_io.h>

// ---- LCD (4-wire SPI, HSPI IOMUX pins; bus shared with touch) ----
#define LCD_CS    15   // strapping pin
#define LCD_DC     2   // strapping pin
#define LCD_SCK   14
#define LCD_MOSI  13
#define LCD_MISO  12   // strapping pin (flash voltage!) — never pull high
// LCD RST is wired to EN (chip reset): no GPIO, soft reset only.
#define LCD_BL    27   // backlight, HIGH = on, PWM via LEDC

// ---- Touch XPT2046 (same SCK/MOSI/MISO as the LCD) — not used in MVP ----
#define TOUCH_CS  33
#define TOUCH_IRQ 36   // input-only, LOW while touched

// ---- RGB LED, common anode: LOW = lit ----
#define RGB_R 22
#define RGB_G 16
#define RGB_B 17

// ---- Audio: DAC -> FM8002E amp. Amp enable is active-LOW ----
#define AUDIO_DAC     26
#define AUDIO_AMP_EN   4

#define BAT_ADC   34   // input-only; divider ratio to be measured
#define BTN_BOOT   0   // active-LOW, usable as a normal button after boot

inline void rgbSet(bool r, bool g, bool b) {
  digitalWrite(RGB_R, r ? LOW : HIGH);
  digitalWrite(RGB_G, g ? LOW : HIGH);
  digitalWrite(RGB_B, b ? LOW : HIGH);
}

// Pins parked through deep sleep (all RTC pads, so gpio_hold_en works there).
// Unheld pads float: the amp (EN active-LOW) would turn on, the backlight
// could glow, the SPI chips would see noise on CS.
constexpr uint8_t SLEEP_HELD[] = {LCD_BL, AUDIO_AMP_EN, LCD_CS, TOUCH_CS};

// Put every peripheral into a quiet, known state before anything else runs.
inline void boardInit() {
  // Amp defaults to ON when EN floats low -> hiss + current. Kill it first.
  pinMode(AUDIO_AMP_EN, OUTPUT);
  digitalWrite(AUDIO_AMP_EN, HIGH);

  // Inverted LED: drive HIGH (off) before it can glow white.
  pinMode(RGB_R, OUTPUT);
  pinMode(RGB_G, OUTPUT);
  pinMode(RGB_B, OUTPUT);
  rgbSet(false, false, false);

  // Keep the touch controller deselected so it never answers on the LCD bus.
  pinMode(TOUCH_CS, OUTPUT);
  digitalWrite(TOUCH_CS, HIGH);
  pinMode(LCD_CS, OUTPUT);
  digitalWrite(LCD_CS, HIGH);
  pinMode(LCD_BL, OUTPUT);
  digitalWrite(LCD_BL, LOW);  // ui::begin() takes it over with LEDC

  // Back from boardSleep(): holds outlive the wake-up and IO0 is still an RTC
  // pad (ext0) — let go, or the backlight and the button stay dead. The levels
  // above are already in the registers, so releasing doesn't glitch.
  for (uint8_t p : SLEEP_HELD) gpio_hold_dis((gpio_num_t)p);
  rtc_gpio_deinit((gpio_num_t)BTN_BOOT);
  pinMode(BTN_BOOT, INPUT_PULLUP);
}

// Deep sleep until BOOT goes LOW; wakes as a fresh boot (rst=deepsleep). Call
// it with the button released: ext0 is level-triggered, held = instant wake.
[[noreturn]] inline void boardSleep() {
  ledcDetach(LCD_BL);
  pinMode(LCD_BL, OUTPUT);
  digitalWrite(LCD_BL, LOW);
  for (uint8_t p : SLEEP_HELD) gpio_hold_en((gpio_num_t)p);
  esp_sleep_enable_ext0_wakeup((gpio_num_t)BTN_BOOT, 0);
  rtc_gpio_pullup_en((gpio_num_t)BTN_BOOT);  // the board has one too; cheap insurance
  rtc_gpio_pulldown_dis((gpio_num_t)BTN_BOOT);
  esp_deep_sleep_start();
}
