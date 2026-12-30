#include "ui.h"
#include <Arduino.h>
#include <Arduino_GFX_Library.h>
#include <string.h>
#include "board.h"
#include "config.h"
#include "fonts.h"

namespace ui {

static Arduino_DataBus *bus = nullptr;
static Arduino_GFX *gfx = nullptr;    // the panel
static Arduino_Canvas *cv = nullptr;  // scratch for ONE zone at a time (no PSRAM: no full framebuffer)

// Zone geometry (docs/UI.md §2), indexed like the Z_* bits.
struct ZoneGeom { int16_t y, h; };
static const ZoneGeom ZG[7] = {
    {0, 18}, {18, 114}, {132, 18}, {150, 52}, {202, 18}, {220, 46}, {266, 54},
};
static const int ZMAX_H = 114;  // canvas height = tallest zone (240x114x2 = 55 KB)

// Z1 (zone-local coordinates)
static const int LIGHT_X = 6, LIGHT_Y = 4, LIGHT_W = 44, LIGHT_H = 106;
static const int LAMP_CX = 28, LAMP_R = 14;
static const int LAMP_CY[3] = {23, 57, 91};
static const int TEXT_X = 58, TEXT_W = 236 - TEXT_X;
static const int CTX_Y = 105, CTX_H = 4;  // context bar: ends where the light's frame does
// Z3
static const int BAR_X = 22, BAR_W = 136, BAR_H = 14, PCT_XR = 198, CD_XR = 236;
static const float H5_WINDOW = 5 * 3600.0f, D7_WINDOW = 7 * 86400.0f;

// ------------------------------------------------------------------ helpers
static uint16_t dimIf(bool lost, uint16_t c) { return lost ? C_DIM : c; }

static uint16_t actColor(Activity a) {
  switch (a) {
    case Activity::Waiting: return C_RED;
    case Activity::Working: return C_YELLOW;
    case Activity::Idle:    return C_GREEN;
    default:                return C_DIM;
  }
}
static const char *actWord(Activity a) {
  switch (a) {
    case Activity::Waiting: return "WAITING";
    case Activity::Working: return "WORKING";
    case Activity::Idle:    return "IDLE";
    case Activity::Off:     return "OFF";
    default:                return "?";
  }
}
static uint16_t lerp565(uint16_t a, uint16_t b, float t) {
  int ar = a >> 11, ag = (a >> 5) & 63, ab = a & 31;
  int br = b >> 11, bg = (b >> 5) & 63, bb = b & 31;
  return (uint16_t)(((ar + (int)lroundf((br - ar) * t)) << 11) |
                    ((ag + (int)lroundf((bg - ag) * t)) << 5) |
                    (ab + (int)lroundf((bb - ab) * t)));
}

// Context fill: a smooth green -> yellow -> orange -> red, fully red from 90 %
// (auto-compaction is near).
static uint16_t ctxColor(int pct) {
  static const struct { int p; uint16_t c; } STOP[] = {
      {0, C_GREEN}, {50, C_YELLOW}, {75, C_ORANGE}, {90, C_RED}};
  if (pct <= 0) return C_GREEN;
  for (size_t i = 1; i < sizeof(STOP) / sizeof(STOP[0]); i++)
    if (pct <= STOP[i].p)
      return lerp565(STOP[i - 1].c, STOP[i].c, (float)(pct - STOP[i - 1].p) / (STOP[i].p - STOP[i - 1].p));
  return C_RED;
}

static uint16_t pctColor(float p) {
  if (p >= 95) return C_RED;
  if (p >= 80) return C_ORANGE;
  if (p >= 50) return C_YELLOW;
  return C_GREEN;
}

static void fmtAge(uint32_t s, char *o, size_t n) {
  if (s < 60)         snprintf(o, n, "<1m");
  else if (s < 3600)  snprintf(o, n, "%lum", (unsigned long)(s / 60));
  else if (s < 86400) snprintf(o, n, "%luh", (unsigned long)(s / 3600));
  else                snprintf(o, n, "%lud", (unsigned long)(s / 86400));
}
static void fmtLeft(uint32_t s, char *o, size_t n) {
  if (s < 3600)       snprintf(o, n, "%lum", (unsigned long)((s + 59) / 60));
  else if (s < 86400) snprintf(o, n, "%lu:%02lu", (unsigned long)(s / 3600), (unsigned long)(s % 3600 / 60));
  else                snprintf(o, n, "%lud%luh", (unsigned long)(s / 86400), (unsigned long)(s % 86400 / 3600));
}

// ---- text on the zone canvas (u8g2 fonts: y is the baseline)
static void font(const uint8_t *f) { cv->setFont(f); }

static int textW(Arduino_GFX *g, const char *s) {
  int16_t x1, y1;
  uint16_t w, h;
  g->getTextBounds(s, 0, 60, &x1, &y1, &w, &h);
  return w ? x1 + w : 0;
}
static int textW(const char *s) { return textW(cv, s); }

static void txt(int x, int y, const char *s, uint16_t c) {
  cv->setTextColor(c);
  cv->setCursor(x, y);
  cv->print(s);
}
static void txtR(int xr, int y, const char *s, uint16_t c) { txt(xr - textW(s), y, s, c); }

// Copy `s` into `out`, cutting whole UTF-8 chars and adding "..." until it fits maxW px.
static const char *fit(const char *s, int maxW, char *out, size_t cap) {
  strlcpy(out, s, cap);
  if (textW(out) <= maxW) return out;
  size_t n = strlen(out);
  while (n > 0) {
    do { n--; } while (n > 0 && ((uint8_t)out[n] & 0xC0) == 0x80);
    if (n + 4 > cap) continue;
    memcpy(out + n, "...", 4);
    if (textW(out) <= maxW) return out;
  }
  out[0] = '\0';
  return out;
}

// Two-line wrap: break at the last space that fits (if it isn't too early),
// the remainder gets fit() with "...".
static void wrap2(const char *s, int maxW, char *l1, char *l2, size_t cap) {
  l2[0] = '\0';
  if (textW(s) <= maxW) { strlcpy(l1, s, cap); return; }
  size_t best = 0, space = 0, len = strlen(s);
  for (size_t i = 1; i <= len && i < cap; i++) {
    if (i < len && ((uint8_t)s[i] & 0xC0) == 0x80) continue;  // mid-char
    memcpy(l1, s, i);
    l1[i] = '\0';
    if (textW(l1) > maxW) break;
    best = i;
    if (i < len && s[i] == ' ') space = i;
  }
  size_t cut = (space > best / 2) ? space : best;
  memcpy(l1, s, cut);
  l1[cut] = '\0';
  const char *rest = s + cut;
  while (*rest == ' ') rest++;
  char tmp[96];
  fit(rest, maxW, tmp, sizeof(tmp));
  strlcpy(l2, tmp, cap);
}

static void zoneBegin(int z) { cv->fillRect(0, 0, SCR_W, ZG[z].h, C_BG); }
static void zoneEnd(int z) { gfx->draw16bitRGBBitmap(0, ZG[z].y, cv->getFramebuffer(), SCR_W, ZG[z].h); }

// ------------------------------------------------------------------ zones
static void fmtClock(uint32_t t, int32_t tz, char *o, size_t n) {
  uint32_t l = t + (uint32_t)tz;
  snprintf(o, n, "%02lu:%02lu", (unsigned long)(l / 3600 % 24), (unsigned long)(l / 60 % 60));
}

// Meeting in progress: no title (you're in it, you know which one). A bar
// styled like the limit rows spans all the room, the time left is in the
// limits' percent font. Fill = share elapsed, red for the first 5 min (it
// just started: join).
static void liveMeeting(const HeaderState &h, bool lost, uint32_t now, int left, int right) {
  char when[8];
  fmtLeft(h.calEnd - now, when, sizeof(when));
  font(F_PCT);
  int wx = right - textW(when);
  if (wx < left) return;
  txt(wx, 13, when, lost ? C_DIM : C_TEXT);

  int bw = wx - 6 - left;
  if (bw < 30) return;  // squeezed out by NO LINK + Slack: the time says enough
  uint32_t span = h.calEnd - h.calStart, done = now - h.calStart;  // span > 0: start <= now < end
  cv->drawRoundRect(left, 2, bw, 14, 3, C_TRACK);
  int fw = (int)((uint64_t)done * (bw - 4) / span);
  uint16_t fc = lost ? C_DIM : done < 5 * 60 ? C_RED : C_TEXT;
  if (fw > 0) cv->fillRoundRect(left + 2, 4, fw, 10, 2, fc);
}

// Meeting between `left` and `right`:
//   upcoming     "<title> 12m"  time right-aligned, title fitted into what's
//                               left; > 1 h: dim start time; <= 5 min: orange
//   in progress  "[======    ] 25m"  liveMeeting()
//   over         nothing — the agent sends the next one at the boundary
static void drawMeeting(const HeaderState &h, int32_t tz, bool lost, uint32_t now, int left, int right) {
  if (now >= h.calEnd) return;
  if (now >= h.calStart) return liveMeeting(h, lost, now, left, right);
  char when[8];
  uint16_t wc = C_TEXT, tc = C_TEXT;
  uint32_t d = h.calStart - now;
  if (d < 3600) {
    fmtLeft(d, when, sizeof(when));
    if (d <= 5 * 60) wc = C_ORANGE;
  } else {
    fmtClock(h.calStart, tz, when, sizeof(when));
    wc = tc = C_DIM;
  }
  if (lost) wc = tc = C_DIM;
  font(F_SMALL_B);
  int wx = right - textW(when);
  if (wx < left) return;
  txt(wx, 13, when, wc);
  int tr = wx - 6;  // title's right edge

  font(F_SMALL);
  int tw = tr - left;
  if (tw < 24) return;  // no room for even "X..."
  char t[64];
  txtR(tr, 13, fit(h.calTitle, tw, t, sizeof(t)), tc);
}

// ---- Z0 status glyphs: 9 px tall (rows 4..12, like the 6x13 digits), as
// narrow as they can be — the meeting title gets whatever is left.
static const int GLYPH_W = 11;

// Wi-Fi: 4 bars by RSSI, all dark while the radio has no IP.
static void wifiGlyph(int x, const NetState &n) {
  int8_t r = n.rssi;
  int bars = !n.up ? 0 : r >= -55 ? 4 : r >= -65 ? 3 : r >= -75 ? 2 : 1;
  for (int i = 0; i < 4; i++) {
    int bh = 3 + 2 * i;
    cv->fillRect(x + 3 * i, 13 - bh, 2, bh, i < bars ? C_TEXT : C_TRACK);
  }
}

// Bluetooth: the rune, 7x9.
static void btGlyph(int x) {
  static const uint8_t RUNE[9] = {0x10, 0x18, 0x54, 0x38, 0x10, 0x38, 0x54, 0x18, 0x10};
  for (int r = 0; r < 9; r++)
    for (int b = 0; b < 7; b++)
      if (RUNE[r] & (0x80 >> b)) cv->drawPixel(x + 2 + b, 4 + r, C_TEXT);
}

// USB: a plug seen from the side, cable on the left.
static void plugGlyph(int x) {
  cv->drawFastHLine(x, 8, 3, C_TEXT);
  cv->fillRect(x + 3, 5, 5, 7, C_TEXT);
  cv->drawFastHLine(x + 8, 6, 3, C_TEXT);
  cv->drawFastHLine(x + 8, 10, 3, C_TEXT);
}

// Battery: a 6x10 upright cell filled from the bottom, then the percentage
// (no "%": the cell is the unit). On a cable the cell turns green and a bolt
// replaces the number — the charger's voltage says little about the charge,
// and with no cell attached it would read ~100 %. Returns the right edge.
static int batteryGlyph(int x, const PowerState &p, bool cable) {
  static const uint8_t BOLT[9] = {0x18, 0x30, 0x60, 0xC0, 0xF8, 0x18, 0x30, 0x60, 0xC0};
  int pct = p.pct < 0 ? 0 : p.pct;
  uint16_t c = cable ? C_GREEN : pct <= 10 ? C_RED : pct <= 20 ? C_ORANGE : C_TEXT;
  cv->fillRect(x + 2, 3, 2, 1, C_DIM);  // terminal
  cv->drawRect(x, 4, 6, 9, C_DIM);
  int h = (pct * 7 + 50) / 100;
  if (h == 0 && pct > 0) h = 1;
  if (h > 0) cv->fillRect(x + 1, 12 - h, 4, h, c);
  x += 6 + 2;
  if (cable) {
    for (int r = 0; r < 9; r++)
      for (int b = 0; b < 5; b++)
        if (BOLT[r] & (0x80 >> b)) cv->drawPixel(x + b, 4 + r, C_GREEN);
    return x + 5;
  }
  if (p.pct < 0) return x - 2;
  char s[4];
  snprintf(s, sizeof(s), "%d", pct);
  font(F_SMALL);
  txt(x, 13, s, c == C_TEXT ? C_DIM : c);
  return x + textW(s);
}

// Z0: link + battery, Slack warning ... next meeting. No clock: the laptop
// shows it. Link trouble replaces the link glyph with a tag; the battery
// stays (it's measured here, not stale) — that's when it matters most.
static void drawHeader(const AppState &st, bool lost, uint32_t now) {
  zoneBegin(0);
  font(F_SMALL_B);
  int x = 4;
  bool viaUsb = false;
  if (st.link.lastStateMs == 0 || lost) {  // stale data on screen: say so
    bool never = st.link.lastStateMs == 0;
    const char *tag = never ? "NO HOST" : "NO LINK";
    uint16_t c = never ? C_DIM : C_RED;
    cv->fillCircle(7, 8, 3, c);
    txt(14, 13, tag, c);
    x = 14 + textW(tag) + 6;
  } else {
    viaUsb = st.link.via == LinkKind::Usb;
    if (viaUsb) plugGlyph(x);
    else if (st.link.via == LinkKind::Ble) btGlyph(x);
    else wifiGlyph(x, st.net);
    x += GLYPH_W + 4;
  }
  x = batteryGlyph(x, st.pwr, st.pwr.usb || viaUsb) + 10;  // USB link = a cable for sure

  font(F_SMALL_B);
  const HeaderState &h = st.hdr;
  if (h.slack > 0) {  // unread DMs / mentions: "S6"
    char s[8];
    snprintf(s, sizeof(s), "S%d", h.slack);
    txt(x, 13, s, lost ? C_DIM : C_ORANGE);
    x += textW(s) + 10;
  }

  if (h.cal && now) drawMeeting(h, st.clock.tz, lost, now, x, 236);

  cv->drawFastHLine(0, ZG[0].h - 1, SCR_W, C_TRACK);
  zoneEnd(0);
}

static void drawClaude(const AppState &st, bool lost, uint32_t now) {
  const FocusState &f = st.claude.focus;
  zoneBegin(1);

  Activity light = (lost || !f.present) ? Activity::Off : f.light;
  cv->drawRoundRect(LIGHT_X, LIGHT_Y, LIGHT_W, LIGHT_H, 10, C_TRACK);
  cv->fillCircle(LAMP_CX, LAMP_CY[0], LAMP_R, light == Activity::Waiting ? C_RED : C_LAMP_OFF_R);
  cv->fillCircle(LAMP_CX, LAMP_CY[1], LAMP_R, light == Activity::Working ? C_YELLOW : C_LAMP_OFF_Y);
  cv->fillCircle(LAMP_CX, LAMP_CY[2], LAMP_R, light == Activity::Idle ? C_GREEN : C_LAMP_OFF_G);

  char a[96], b[96];
  if (!f.present || !f.hasFocus) {
    font(F_SMALL);
    txt(TEXT_X, 60, f.present ? "no active sessions" : "no data", C_DIM);
  } else {
    const char *word = actWord(f.activity);
    font(F_STATUS);
    txt(TEXT_X, 26, word, dimIf(lost, actColor(f.activity)));
    int ww = textW(word);
    if (now && f.since && now >= f.since) {
      fmtAge(now - f.since, a, sizeof(a));
      font(F_SMALL);
      txt(TEXT_X + ww + 6, 26, a, C_DIM);
    }

    font(F_MED);
    txt(TEXT_X, 46, fit(f.project, TEXT_W, a, sizeof(a)), dimIf(lost, C_TEXT));

    font(F_SMALL);
    wrap2(f.detail, TEXT_W, a, b, sizeof(a));
    txt(TEXT_X, 64, a, dimIf(lost, C_TEXT));
    txt(TEXT_X, 78, b, dimIf(lost, C_TEXT));

    char meta[64] = "", part[24];
    if (f.model[0]) strlcat(meta, f.model, sizeof(meta));
    if (f.ctx >= 0) {
      snprintf(part, sizeof(part), "%sctx %d%%", meta[0] ? " | " : "", f.ctx);
      strlcat(meta, part, sizeof(meta));
    }
    if (f.cost >= 0) {
      snprintf(part, sizeof(part), "%s$%.2f", meta[0] ? " | " : "", f.cost);
      strlcat(meta, part, sizeof(meta));
    }
    txt(TEXT_X, 99, fit(meta, TEXT_W, a, sizeof(a)), C_DIM);

    if (f.ctx >= 0) {  // context fill under the meta line; bottom = traffic light's
      int pct = f.ctx > 100 ? 100 : f.ctx;
      int fill = pct * TEXT_W / 100;
      cv->fillRect(TEXT_X, CTX_Y, TEXT_W, CTX_H, C_TRACK);
      if (fill > 0) cv->fillRect(TEXT_X, CTX_Y, fill, CTX_H, lost ? C_DIM : ctxColor(pct));
    }
  }
  cv->drawFastHLine(0, ZG[1].h - 1, SCR_W, C_TRACK);
  zoneEnd(1);
}

static void drawSessions(const AppState &st, bool lost) {
  const ChipsState &c = st.claude.chips;
  zoneBegin(2);
  font(F_SMALL);
  int right = 236;
  if (c.acct[0]) {
    txtR(236, 13, c.acct, C_DIM);
    right -= textW(c.acct) + 8;
  }
  char buf[32];
  int x = 4, shown = 0;
  for (; shown < c.n; shown++) {
    const char *p = fit(c.items[shown].project, 70, buf, sizeof(buf));
    int w = 9 + textW(p);
    if (x + w > right - 24) break;  // leave room for "+N"
    cv->fillCircle(x + 3, 9, 3, dimIf(lost, actColor(c.items[shown].activity)));
    txt(x + 9, 13, p, dimIf(lost, C_TEXT));
    x += w + 12;
  }
  int hidden = c.more + (c.n - shown);
  if (hidden > 0) {
    snprintf(buf, sizeof(buf), "+%d", hidden);
    txt(x, 13, buf, C_DIM);
  }
  zoneEnd(2);
}

// Bar carried over from claude-esp32bar: fill = usage; the 2px marker = how far
// through the reset window we are (white over the fill, red over the track).
static void limitRow(int y, const char *label, const Limit &l, bool known, float window,
                     uint32_t now, bool lost) {
  font(F_SMALL);
  txt(4, y + 13, label, C_DIM);
  cv->drawRoundRect(BAR_X, y + 2, BAR_W, BAR_H, 3, C_TRACK);

  if (!known || !l.known) {
    font(F_PCT);
    txtR(PCT_XR, y + 13, "--", C_DIM);
    return;
  }
  if (l.reset && now && now >= l.reset) {  // window rolled over, no fresh API reply yet (FR-C5)
    font(F_PCT);
    txtR(PCT_XR, y + 13, "0%", C_DIM);
    font(F_SMALL);
    txtR(CD_XR, y + 13, "reset", C_DIM);
    return;
  }

  uint16_t col = dimIf(lost, pctColor(l.pct));
  int fw = (int)lroundf(constrain(l.pct, 0.0f, 100.0f) / 100.0f * (BAR_W - 4));
  if (fw > 0) cv->fillRoundRect(BAR_X + 2, y + 4, fw, BAR_H - 4, 2, col);

  char pct[8], cd[12] = "";
  if (l.reset && now) {
    float el = constrain(1.0f - (float)(l.reset - now) / window, 0.0f, 1.0f);
    int mx = BAR_X + 2 + (int)lroundf(el * (BAR_W - 6));
    uint16_t mc = lost ? C_DIM : (mx < BAR_X + 2 + fw ? C_TEXT : C_RED);
    cv->fillRect(mx, y + 4, 2, BAR_H - 4, mc);
    fmtLeft(l.reset - now, cd, sizeof(cd));
  }
  snprintf(pct, sizeof(pct), "%d%%", (int)lroundf(l.pct));
  font(F_PCT);
  txtR(PCT_XR, y + 13, pct, col);
  font(F_SMALL);
  txtR(CD_XR, y + 13, cd, C_DIM);
}

static void drawLimits(const AppState &st, bool lost, uint32_t now) {
  const LimitsState &L = st.claude.limits;
  zoneBegin(3);
  limitRow(4, "5h", L.h5, L.known, H5_WINDOW, now, lost);
  limitRow(30, "7d", L.d7, L.known, D7_WINDOW, now, lost);
  zoneEnd(3);
}

static void drawPrHead(const AppState &st, bool lost, uint32_t now) {
  const PrHead &h = st.prs.head;
  zoneBegin(4);
  cv->drawFastHLine(0, 1, SCR_W, C_TRACK);
  font(F_SMALL_B);
  txt(4, 14, "PULL REQUESTS", lost ? C_DIM : C_ACCENT);
  font(F_SMALL);
  if (!h.present) {
    txtR(236, 14, "not configured", C_DIM);
  } else {
    uint32_t age = (now && h.at && now >= h.at) ? now - h.at : 0;
    char a[8] = "", buf[24];
    if (h.at) fmtAge(age, a, sizeof(a));
    bool stale = !h.at || age > 15 * 60;
    if (h.ok) {
      txtR(236, 14, a, lost ? C_DIM : stale ? C_ORANGE : C_DIM);
    } else {
      snprintf(buf, sizeof(buf), "%s %s", h.err[0] ? h.err : "err", a);
      txtR(236, 14, buf, lost ? C_DIM : stale ? C_RED : C_ORANGE);
    }
  }
  zoneEnd(4);
}

// Vertical arrow with its right edge at xr, spanning rows top..top+h-1.
// Drawn rather than a glyph: the digits-only counter font has no arrows.
// Odd widths keep it pixel-symmetric around the apex column.
static void arrow(int xr, int top, int h, bool up, uint16_t c) {
  const int HALF = 9, HEAD_H = 11, SHAFT_HALF = 3;  // 19 px wide head, 7 px shaft
  int cx = xr - HALF, bot = top + h - 1;
  if (up) {
    cv->fillTriangle(cx, top, cx - HALF, top + HEAD_H, cx + HALF, top + HEAD_H, c);
    cv->fillRect(cx - SHAFT_HALF, top + HEAD_H, 2 * SHAFT_HALF + 1, h - HEAD_H, c);
  } else {
    cv->fillTriangle(cx, bot, cx - HALF, bot - HEAD_H, cx + HALF, bot - HEAD_H, c);
    cv->fillRect(cx - SHAFT_HALF, top, 2 * SHAFT_HALF + 1, h - HEAD_H, c);
  }
}

// Big number plus an arrow as tall as the digits instead of a caption:
// up = my PRs (outgoing), down = review queue (incoming). `ready` (mine only)
// trails as "6/1" with a green 1 and frame: approved, mergeable, my move.
static void counterTile(int x, int n, int ready, bool up, bool accent, bool lost) {
  bool hot = accent && !lost, go = n >= 0 && ready > 0;
  cv->drawRoundRect(x, 2, 114, 42, 6, hot ? C_ACCENT : go && !lost ? C_GREEN : C_TRACK);
  font(F_BIG);
  int16_t dx, dy;
  uint16_t dw, dh;
  cv->getTextBounds("0", x + 10, 37, &dx, &dy, &dw, &dh);  // digit box: the arrow matches it
  if (n < 0) {
    font(F_MED);
    txt(x + 10, 30, "--", C_DIM);
  } else {
    char buf[16];
    if (go) {  // 18 px per glyph: "12/3" still clears the arrow (x+86), "12/10" doesn't
      snprintf(buf, sizeof(buf), "%d/%d", n, ready);
      bool fits = textW(buf) <= 72;
      snprintf(buf, sizeof(buf), "%d", n);
      txt(x + 10, 37, buf, lost ? C_DIM : C_TEXT);
      if (!fits) font(F_MED);
      snprintf(buf, sizeof(buf), "%d", ready);
      cv->setTextColor(C_DIM);
      cv->print("/");  // printed on from the cursor: digit spacing, no measuring
      cv->setTextColor(lost ? C_DIM : C_GREEN);
      cv->print(buf);
    } else {
      snprintf(buf, sizeof(buf), "%d", n);
      txt(x + 10, 37, buf, lost ? C_DIM : accent ? C_ACCENT : C_TEXT);
    }
  }
  arrow(x + 104, dy, dh, up, hot ? C_ACCENT : C_DIM);
}

static void drawPrCount(const AppState &st, bool lost) {
  zoneBegin(5);
  if (st.prs.head.present) {
    counterTile(4, st.prs.counts.mine, st.prs.counts.ready, true, false, lost);
    counterTile(122, st.prs.counts.review, 0, false, st.prs.counts.review > 0, lost);
  }
  zoneEnd(5);
}

// Review queue first; if it's empty, my own PRs (repo#num in grey instead of accent).
static void drawPrList(const AppState &st, bool lost, uint32_t now) {
  zoneBegin(6);
  const PrRows &r = st.prs.rows;
  if (st.prs.head.present) {
    bool review = r.nReview > 0;
    const PrItem *items = review ? r.review : r.mine;
    uint8_t n = review ? r.nReview : r.nMine;
    font(F_SMALL);
    if (n == 0 && st.prs.counts.mine == 0 && st.prs.counts.review == 0) txt(4, 13, "nothing open", C_DIM);
    for (int i = 0; i < n; i++) {
      const PrItem &p = items[i];
      int y = 13 + i * 18;
      char age[8] = "", ref[32], ref2[32], title[96];
      if (now && p.upd && now >= p.upd) fmtAge(now - p.upd, age, sizeof(age));
      txtR(236, y, age, C_DIM);
      int right = 236 - textW(age) - 6;
      snprintf(ref, sizeof(ref), "%s#%lu", p.repo, (unsigned long)p.num);
      fit(ref, 96, ref2, sizeof(ref2));
      uint16_t refC = (lost || p.draft || !review) ? C_DIM : C_ACCENT;
      txt(4, y, ref2, refC);
      int x = 4 + textW(ref2) + 6;
      txt(x, y, fit(p.title, right - x, title, sizeof(title)), (lost || p.draft) ? C_DIM : C_TEXT);
    }
  }
  zoneEnd(6);
}

// ------------------------------------------------------------------ public
bool begin() {
  // HSPI host = the IOMUX pins 14/13/12/15, so 40 MHz is safe. When touch
  // arrives both devices move to one shared SPIClass (docs/HARDWARE.md §3.2).
  bus = new Arduino_ESP32SPI(LCD_DC, LCD_CS, LCD_SCK, LCD_MOSI, LCD_MISO, HSPI);
  // RST is tied to EN -> GFX_NOT_DEFINED; the driver issues SWRESET instead.
  gfx = new Arduino_ST7789(bus, GFX_NOT_DEFINED, DISPLAY_ROTATION, LCD_IPS, SCR_W, SCR_H);

  ledcAttach(LCD_BL, 5000, 8);
  setBacklight(BL_FULL);

  bool ok = gfx->begin(LCD_SPI_HZ);
  gfx->fillScreen(C_BG);
  gfx->setTextWrap(false);
  gfx->setUTF8Print(true);

  cv = new Arduino_Canvas(SCR_W, ZMAX_H, nullptr);
  if (!cv->begin(GFX_SKIP_OUTPUT_BEGIN)) {
    Serial.println("ui: zone canvas allocation failed");
    delete cv;
    cv = nullptr;
    return false;
  }
  cv->setTextWrap(false);
  cv->setUTF8Print(true);
  return ok;
}

void setBacklight(uint8_t duty) { ledcWrite(LCD_BL, duty); }

void sleep() {
  setBacklight(0);
  gfx->displayOff();  // SLPIN: controller and panel drop to a few uA
}

void colorTest() {
  const uint16_t cols[] = {0xF800, 0x07E0, 0x001F, 0xFFFF, 0x0000};
  const char *names[] = {"RED", "GREEN", "BLUE", "WHITE", "BLACK"};
  for (;;) {
    for (int k = 0; k < 5; k++) {
      Serial.printf("DISPLAY_TEST: %s\n", names[k]);
      gfx->fillScreen(cols[k]);
      gfx->setTextSize(2);
      gfx->setTextColor(k == 3 ? 0x0000 : 0xFFFF);
      gfx->setCursor(8, 8);
      gfx->print(names[k]);
      delay(1500);
    }
  }
}

static void gCenter(const uint8_t *f, int y, const char *s, uint16_t c) {
  gfx->setFont(f);
  gfx->setTextColor(c);
  gfx->setCursor((SCR_W - textW(gfx, s)) / 2, y);
  gfx->print(s);
}

void drawBoot() {
  gfx->fillScreen(C_BG);
  gCenter(F_STATUS, 150, "work-monitor", C_ACCENT);
  char v[40];
  snprintf(v, sizeof(v), "fw %s  proto %d", WM_FW_VERSION, WM_PROTO);
  gCenter(F_SMALL, 178, v, C_DIM);
  gCenter(F_SMALL, 196, "waiting for host...", C_DIM);
}

void render(const AppState &st, uint16_t zones, bool lost) {
  if (!cv) return;
  uint32_t now = st.clock.now(millis());
  if (zones & Z_HEADER)   drawHeader(st, lost, now);
  if (zones & Z_CLAUDE)   drawClaude(st, lost, now);
  if (zones & Z_SESSIONS) drawSessions(st, lost);
  if (zones & Z_LIMITS)   drawLimits(st, lost, now);
  if (zones & Z_PRHEAD)   drawPrHead(st, lost, now);
  if (zones & Z_PRCOUNT)  drawPrCount(st, lost);
  if (zones & Z_PRLIST)   drawPrList(st, lost, now);
}

}  // namespace ui
