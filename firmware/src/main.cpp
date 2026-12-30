/*
 * Work Monitor — firmware
 * -----------------------
 * Board : LCDwiki E32R32P (ESP32-32E, ST7789 240x320 IPS, CH340C USB-UART)
 * Link  : USB serial, one JSON per line (docs/PROTOCOL.md); the -wifi / -ble
 *         builds add the same lines over TCP / BLE GATT (docs/TRANSPORTS.md);
 *         -wifi-ble has both and runs one per boot (radio.h).
 *
 * The host agent sends full snapshots; this firmware parses them, redraws only
 * the zones whose data changed (docs/UI.md), keeps host time ticking for
 * countdowns/ages, and greys everything out when the host goes quiet.
 * The header also shows the link (Wi-Fi / BLE / USB) and the battery (power.cpp).
 * BOOT held = deep sleep, BOOT pressed = wake up.
 */
#include <Arduino.h>
#include <Preferences.h>
#include "board.h"
#include "config.h"
#include "model.h"
#include "link_serial.h"
#include "power.h"
#include "protocol.h"
#include "ui.h"
#if WM_WIFI
#include "link_wifi.h"
#endif
#if WM_BLE
#include "link_ble.h"
#endif
#if WM_WIFI || WM_BLE
#include "pairkey.h"
#include "radio.h"
#endif

static AppState st;  // static storage -> zero-initialized
static LinkCtx usb = {&Serial, LinkKind::Usb, true, ""};  // the cable is trusted
static bool firstFrame = false;  // boot screen stays until the first snapshot
static bool linkLost = true;
static bool dimmed = false;      // 10 min of NO LINK
static uint16_t pending = 0;     // zones waiting to be redrawn
static uint32_t lastMinute = 0;

static uint32_t bumpBootCounter() {
  Preferences p;
  p.begin("wm", false);
  uint32_t n = p.getUInt("boots", 0) + 1;
  p.putUInt("boots", n);
  p.end();
  return n;
}

static void rgbBootBlink() {
  rgbSet(true, false, false);  delay(150);
  rgbSet(false, true, false);  delay(150);
  rgbSet(false, false, true);  delay(150);
  rgbSet(false, false, false);
}

// Onboard LED mirrors the traffic light: red / yellow (R+G) / green / off.
static void mirrorRgb() {
#if RGB_MIRROR
  Activity a = (linkLost || !st.claude.focus.present) ? Activity::Off : st.claude.focus.light;
  rgbSet(a == Activity::Waiting || a == Activity::Working,
         a == Activity::Working || a == Activity::Idle, false);
#endif
}

// The only place that writes the backlight (UI.md §6): full on a cable,
// BL_BAT on battery, BL_DIM after 10 min of NO LINK. The USB link counts as a
// cable too (USB_SENSE=0 builds).
static void applyBacklight() {
  static int cur = -1;
  bool cable = st.pwr.usb || (!linkLost && st.link.via == LinkKind::Usb);
  uint8_t lvl = dimmed ? BL_DIM : cable ? BL_FULL : BL_BAT;
  if (lvl != cur) {
    cur = lvl;
    ui::setBacklight(lvl);
  }
}

// Deep sleep (UI.md §6). The screen goes dark the moment the hold registers,
// so you know to let go; the board sleeps once the button has been up for
// SLEEP_QUIET_MS — asleep with IO0 still LOW it would wake right back up.
[[noreturn]] static void sleepNow() {
  ui::sleep();
  rgbSet(false, false, false);
#if WM_WIFI
  wifilink::stop();
#endif
#if WM_BLE
  blelink::stop();
#endif
  Serial.println("sleep: until BOOT is pressed");
  Serial.flush();
  for (uint32_t up = millis(); millis() - up < SLEEP_QUIET_MS; delay(5))
    if (digitalRead(BTN_BOOT) == LOW) up = millis();
  boardSleep();
}

#if WM_WIFI || WM_BLE
// cmd radio: the choice is in NVS, the reply is out; the other radio's memory
// is only available from a fresh boot (radio.cpp).
[[noreturn]] static void restartForRadio() {
#if WM_WIFI
  wifilink::drop();  // the agent sees the close; the restart takes the radio down anyway
  delay(50);
#endif
#if WM_BLE
  blelink::stop();
#endif
  Serial.println("radio: restarting");
  Serial.flush();
  ESP.restart();
  for (;;) {}
}
#endif

// BOOT (IO0) held for SLEEP_HOLD_MS = sleep. `down` starts true so the press
// that woke the board can't put it straight back to sleep: only a press that
// follows a release counts.
static void pollButton() {
  static bool down = true, armed = false;
  static uint32_t tDown = 0, tEdge = 0;
  uint32_t now = millis();
  bool pressed = digitalRead(BTN_BOOT) == LOW;

  if (pressed != down && now - tEdge > DEBOUNCE_MS) {
    tEdge = now;
    down = pressed;
    if (pressed) {
      tDown = now;
      armed = true;
    }
  }
  if (down && armed && now - tDown >= SLEEP_HOLD_MS) sleepNow();
}

// NO LINK after 30 s without a snapshot, dim after 10 min (PROTOCOL.md §6);
// once a minute, redraw the zones that show clocks and ages.
static void watchdog() {
  uint32_t ms = millis();
  uint32_t since = st.link.lastStateMs ? ms - st.link.lastStateMs : ms;
  bool lost = st.link.lastStateMs == 0 || since > LINK_LOST_MS;
  if (lost != linkLost) {
    linkLost = lost;
    pending |= Z_ALL;
    mirrorRgb();
  }
  dimmed = since > LINK_DIM_MS;
  uint32_t minute = st.clock.now(ms) / 60;
  if (minute != lastMinute) {
    lastMinute = minute;
    pending |= Z_TICKING;
  }
}

void setup() {
#if WM_WIFI || WM_BLE
  uint32_t btFreed = radio::begin();  // first: the freed block lands in an empty heap
#endif
  boardInit();
  seriallink::begin();
  power::begin(st);  // right after Serial.begin(): takes over the RX pad pull
  st.boots = bumpBootCounter();
  Serial.printf("work-monitor fw %s proto %d board %s boot #%lu\n",
                WM_FW_VERSION, WM_PROTO, WM_BOARD, (unsigned long)st.boots);

  bool ok = ui::begin();
  Serial.printf("display: %s, heap %lu, max block %lu\n", ok ? "ok" : "FAILED",
                (unsigned long)ESP.getFreeHeap(), (unsigned long)ESP.getMaxAllocHeap());
#if DISPLAY_TEST
  ui::colorTest();  // never returns
#endif

  rgbBootBlink();
  ui::drawBoot();
#if WM_WIFI || WM_BLE
  pairkey::begin();     // the name + key both radios use
  radio::Mode rm = radio::mode();
  Serial.printf("radio: %s (bluetooth memory freed: %lu)\n", radio::name(rm), (unsigned long)btFreed);
#endif
#if WM_WIFI
  wifilink::begin(st, rm == radio::Mode::Wifi);  // before the hello: it reports saved networks + host
#endif
#if WM_BLE
  if (rm == radio::Mode::Ble) blelink::begin(st);
#endif

  // On macOS opening the port resets the board, so whatever the host sent
  // while opening arrives mid-boot as a fragment with no newline. Left in
  // place, it would glue itself to the first real line and get it ignored.
  seriallink::flush();
  proto::sendHello(st, usb);  // tells the host we're ready: it sends a snapshot right away
}

// One line from either link; replies go back the way it came.
static void handle(char *line, size_t len, LinkCtx &ctx) {
  uint32_t t0 = millis();
  uint16_t changed = 0;
  proto::Result r = proto::handleLine(line, len, st, ctx, changed);
  if (r == proto::Result::AuthFail) {
#if WM_WIFI
    if (ctx.kind == LinkKind::Wifi) wifilink::drop();
#endif
#if WM_BLE
    if (ctx.kind == LinkKind::Ble) blelink::drop();
#endif
  }
  if (r != proto::Result::State) return;

  if (!firstFrame || linkLost) changed = Z_ALL;  // replace boot screen / un-grey
  if (st.link.via != ctx.kind) {                 // header icon follows the link
    st.link.via = ctx.kind;
    changed |= Z_HEADER;
  }
  firstFrame = true;
  linkLost = false;
  dimmed = false;
  mirrorRgb();

  pending |= changed;
  ui::render(st, pending, linkLost);
  pending = 0;
  st.link.lastApplyMs = millis() - t0;
  proto::sendAck(ctx, st.link.lastSeq, st.link.lastApplyMs);
}

void loop() {
  char *line;
  size_t len;
  while (seriallink::poll(line, len, st)) handle(line, len, usb);
#if WM_WIFI || WM_BLE
  LinkCtx *ctx;
#endif
#if WM_WIFI
  while (wifilink::poll(line, len, st, ctx)) handle(line, len, *ctx);
#endif
#if WM_BLE
  while (blelink::poll(line, len, st, ctx)) handle(line, len, *ctx);
#endif

#if WM_WIFI || WM_BLE
  if (radio::restartDue()) restartForRadio();
#endif
  pollButton();
  watchdog();
  if (power::poll(st)) pending |= Z_HEADER;
  applyBacklight();
  if (pending && firstFrame) {
    ui::render(st, pending, linkLost);
    pending = 0;
  }
  delay(2);
}
