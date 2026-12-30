#include "power.h"
#include <Arduino.h>
#include <driver/gpio.h>
#include <stdlib.h>
#include "board.h"
#include "config.h"

namespace power {

static const gpio_num_t USB_RX = GPIO_NUM_3;  // U0RXD <- CH340C TXD

// Typical Li-Po open-circuit curve. Under the board's load (Wi-Fi bursts,
// backlight) the cell reads somewhat lower; calibrate with a full discharge
// (HARDWARE.md §3). 0 % is set where the 3.3 V rail is expected to give up.
static const struct { uint16_t mv; uint8_t pct; } CURVE[] = {
    {3450, 0},  {3610, 5},  {3690, 10}, {3730, 20}, {3770, 30}, {3800, 40},
    {3840, 50}, {3870, 60}, {3950, 70}, {4020, 80}, {4110, 90}, {4200, 100},
};
static const int N_CURVE = sizeof(CURVE) / sizeof(CURVE[0]);

static uint32_t lastMs = 0;
static int32_t ema = 0;       // mV x16: fixed point keeps a slow EMA from sticking
static uint8_t usbVotes = 0;  // bursts in a row that disagree with st.pwr.usb

static int toPct(int mv) {
  if (mv <= CURVE[0].mv) return 0;
  for (int i = 1; i < N_CURVE; i++)
    if (mv < CURVE[i].mv)
      return CURVE[i - 1].pct + (mv - CURVE[i - 1].mv) * (CURVE[i].pct - CURVE[i - 1].pct) /
                                    (CURVE[i].mv - CURVE[i - 1].mv);
  return 100;
}

static int readMv() {
  uint32_t sum = 0;
  for (int i = 0; i < 16; i++) sum += analogReadMilliVolts(BAT_ADC);
  return (int)(sum / 16) * 2;  // divider x2 (HARDWARE.md §2)
}

// A powered CH340C holds its TXD high between bytes; unpowered, the pad falls
// to our pull-down. A byte in flight has high bits too (stop bit at least), so
// one high sample across ~160 us — longer than a whole 0x00 frame — means power.
static bool cableIn() {
#if USB_SENSE
  for (int i = 0; i < 8; i++) {
    if (gpio_get_level(USB_RX)) return true;
    delayMicroseconds(20);
  }
#endif
  return false;
}

void begin(AppState &st) {
#if USB_SENSE
  // The Arduino core pulls RX up, which would read "cable in" forever.
  gpio_pullup_dis(USB_RX);
  gpio_pulldown_en(USB_RX);
  delayMicroseconds(50);
#endif
  st.pwr.usb = cableIn();
  int mv = readMv();
  ema = mv * 16;
  st.pwr.mv = (uint16_t)mv;
  st.pwr.pct = (int8_t)toPct(mv);
  lastMs = millis();
}

bool poll(AppState &st) {
  uint32_t now = millis();
  if (now - lastMs < BAT_SAMPLE_MS) return false;
  lastMs = now;
  bool changed = false;

  int mv = readMv();
  bool usb = cableIn();
  if (usb == st.pwr.usb) {
    usbVotes = 0;
  } else if (++usbVotes >= 2) {  // debounce: two bursts in a row
    usbVotes = 0;
    st.pwr.usb = usb;
    ema = mv * 16;  // the charger moves the voltage at once: restart the average
    st.pwr.pct = -1;
    changed = true;
  }

  ema += (mv * 16 - ema) / 8;
  st.pwr.mv = (uint16_t)(ema / 16);
  int p = toPct(st.pwr.mv);
  if (st.pwr.pct < 0 || abs(p - st.pwr.pct) >= 2) {  // no 54/55 flicker
    st.pwr.pct = (int8_t)p;
    changed = true;
  }
  return changed;
}

}  // namespace power
