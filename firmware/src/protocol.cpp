#include "protocol.h"
#include <Arduino.h>
#include <ArduinoJson.h>
#include <string.h>
#include "config.h"
#if WM_WIFI
#include "link_wifi.h"
#endif
#if WM_WIFI || WM_BLE
#include "pairkey.h"
#include "radio.h"
#endif

namespace proto {

// ------------------------------------------------------------------ output
// One write per message: on TCP that is one segment instead of dozens.
static void emit(JsonDocument &doc, Print *out) {
  char tmp[512];
  size_t n = serializeJson(doc, tmp, sizeof(tmp) - 1);
  tmp[n++] = '\n';
  out->write((const uint8_t *)tmp, n);
}

static void netFields(JsonObject w, const NetState &n) {
  w["host"] = n.host;
  if (n.up) {
    w["ssid"] = n.ssid;
    w["ip"] = n.ip;
    w["rssi"] = n.rssi;
  }
  if (n.ipMs) w["ip_ms"] = n.ipMs;  // boot -> first IP: how long a reconnect really takes
}

// Why the last boot happened: tells a brown-out on unplugging from a crash.
const char *resetReason() {
  switch (esp_reset_reason()) {
    case ESP_RST_POWERON:  return "poweron";
    case ESP_RST_EXT:      return "ext";
    case ESP_RST_SW:       return "sw";
    case ESP_RST_PANIC:    return "panic";
    case ESP_RST_INT_WDT:  return "int_wdt";
    case ESP_RST_TASK_WDT: return "task_wdt";
    case ESP_RST_WDT:      return "wdt";
    case ESP_RST_BROWNOUT: return "brownout";
    case ESP_RST_DEEPSLEEP: return "deepsleep";
    default:               return "other";
  }
}

void sendHello(const AppState &st, const LinkCtx &ctx) {
  JsonDocument d;
  d["t"] = "hello";
  d["proto"] = WM_PROTO;
  d["fw"] = WM_FW_VERSION;
  d["board"] = WM_BOARD;
  d["w"] = SCR_W;
  d["h"] = SCR_H;
  d["heap"] = ESP.getFreeHeap();
  d["heap_min"] = ESP.getMinFreeHeap();  // low-water mark: two radios share ~300 KB
  d["boots"] = st.boots;
  d["rst"] = resetReason();
  d["up"] = millis() / 1000;
  d["link"] = ctx.kind == LinkKind::Wifi ? "wifi" : ctx.kind == LinkKind::Ble ? "ble" : "usb";
  if (ctx.wireless()) d["nonce"] = ctx.nonce;
  if (st.net.built) {
    JsonObject w = d["wifi"].to<JsonObject>();
    w["nets"] = st.net.nets;
    netFields(w, st.net);
  }
#if WM_BLE
  JsonObject b = d["ble"].to<JsonObject>();
  b["name"] = pairkey::name();
  b["conn"] = st.ble.conn;
#endif
#if WM_WIFI || WM_BLE
  d["paired"] = pairkey::has();
  d["radio"] = radio::name(radio::mode());  // the one running; -wifi-ble switches with cmd radio
#endif
  d["bat_mv"] = st.pwr.mv;  // smoothed, divider x2 (power.cpp)
  d["bat_pct"] = st.pwr.pct;
  d["usb_pwr"] = st.pwr.usb;
  emit(d, ctx.out);
}

void sendAck(const LinkCtx &ctx, uint32_t seq, uint32_t ms) {
  JsonDocument d;
  d["t"] = "ack";
  d["seq"] = seq;
  d["ms"] = ms;
  emit(d, ctx.out);
}

void sendErr(Print *out, const char *code, const char *msg, long seq) {
  JsonDocument d;
  d["t"] = "err";
  d["code"] = code;
  d["msg"] = msg;
  if (seq >= 0) d["seq"] = seq;
  emit(d, out);
}

void sendNet(Print *out, const NetState &n) {
  JsonDocument d;
  JsonObject o = d.to<JsonObject>();
  o["t"] = "net";
  netFields(o, n);
  emit(d, out);
}

// ------------------------------------------------------------------ strings
// strlcpy may cut a multi-byte UTF-8 char in half; drop the partial tail.
static void utf8TrimTail(char *s) {
  size_t n = strlen(s);
  size_t i = n;
  while (i > 0 && ((uint8_t)s[i - 1] & 0xC0) == 0x80) i--;
  if (i == 0) { s[0] = '\0'; return; }
  uint8_t lead = (uint8_t)s[i - 1];
  size_t need = lead < 0x80 ? 1 : lead >= 0xF0 ? 4 : lead >= 0xE0 ? 3 : lead >= 0xC0 ? 2 : 1;
  if (n - (i - 1) < need) s[i - 1] = '\0';
}

// The agent truncates with "…" (U+2026), which the u8g2 fonts lack. "..." is
// the same 3 bytes, so it is swapped in place.
static void fixEllipsis(char *s) {
  for (char *p = s; (p = strstr(p, "\xE2\x80\xA6")) != nullptr; p += 3) memcpy(p, "...", 3);
}

static void copyStr(char *dst, size_t cap, JsonVariantConst v) {
  const char *s = v.is<const char *>() ? v.as<const char *>() : "";
  strlcpy(dst, s, cap);
  utf8TrimTail(dst);
  fixEllipsis(dst);
}

static Activity parseAct(JsonVariantConst v) {
  const char *s = v.is<const char *>() ? v.as<const char *>() : "";
  if (!strcmp(s, "waiting")) return Activity::Waiting;
  if (!strcmp(s, "working")) return Activity::Working;
  if (!strcmp(s, "idle"))    return Activity::Idle;
  if (!strcmp(s, "off") || !strcmp(s, "offline")) return Activity::Off;
  return Activity::Unknown;
}

// ------------------------------------------------------------------ claude
static void parseLimit(JsonVariantConst v, Limit &l) {
  if (v.isNull() || v["pct"].isNull()) return;  // stays {known=false}
  l.known = true;
  l.pct = v["pct"].as<float>();
  l.reset = v["reset"].isNull() ? 0 : v["reset"].as<uint32_t>();
}

static void parseClaude(JsonVariantConst c, ClaudeState &o) {
  if (c.isNull()) return;  // present=false -> "no data"
  FocusState &f = o.focus;
  f.present = true;
  f.light = parseAct(c["light"]);
  JsonVariantConst fv = c["focus"];
  f.hasFocus = !fv.isNull();
  if (f.hasFocus) {
    copyStr(f.project, sizeof(f.project), fv["project"]);
    f.activity = parseAct(fv["activity"]);
    copyStr(f.detail, sizeof(f.detail), fv["detail"]);
    f.since = fv["since"] | 0UL;
    copyStr(f.model, sizeof(f.model), fv["model"]);
    f.ctx = fv["ctx"].isNull() ? -1 : (int16_t)lroundf(fv["ctx"].as<float>());
    f.cost = fv["cost"].isNull() ? -1.0f : fv["cost"].as<float>();
  }

  ChipsState &ch = o.chips;
  for (JsonVariantConst s : c["sessions"].as<JsonArrayConst>()) {
    if (ch.n >= 3) break;
    copyStr(ch.items[ch.n].project, sizeof(ch.items[0].project), s["project"]);
    ch.items[ch.n].activity = parseAct(s["activity"]);
    ch.n++;
  }
  ch.more = c["more"] | 0;

  JsonVariantConst L = c["limits"];
  if (!L.isNull()) {
    o.limits.known = true;
    parseLimit(L["h5"], o.limits.h5);
    parseLimit(L["d7"], o.limits.d7);
    copyStr(ch.acct, sizeof(ch.acct), L["acct"]);
  }
}

// ------------------------------------------------------------------ prs
static uint8_t parseItems(JsonVariantConst arr, PrItem *out) {
  uint8_t n = 0;
  for (JsonVariantConst it : arr.as<JsonArrayConst>()) {
    if (n >= 3) break;
    PrItem &p = out[n++];
    copyStr(p.repo, sizeof(p.repo), it["repo"]);
    p.num = it["num"] | 0UL;
    copyStr(p.title, sizeof(p.title), it["title"]);
    p.upd = it["upd"] | 0UL;
    p.draft = it["draft"] | false;
  }
  return n;
}

static void parsePrs(JsonVariantConst v, PrState &o) {
  o.counts.mine = o.counts.review = -1;
  if (v.isNull()) return;  // present=false -> "not configured"
  o.head.present = true;
  o.head.ok = v["ok"] | false;
  o.head.at = v["at"].isNull() ? 0 : v["at"].as<uint32_t>();
  copyStr(o.head.err, sizeof(o.head.err), v["err"]);
  o.counts.mine = v["mine"]["n"].isNull() ? -1 : v["mine"]["n"].as<int16_t>();
  o.counts.review = v["review"]["n"].isNull() ? -1 : v["review"]["n"].as<int16_t>();
  o.counts.ready = v["mine"]["ready"] | 0;
  o.rows.nMine = parseItems(v["mine"]["items"], o.rows.mine);
  o.rows.nReview = parseItems(v["review"]["items"], o.rows.review);
}

// ------------------------------------------------------------------ header
static void parseHeader(JsonVariantConst cal, JsonVariantConst slack, HeaderState &o) {
  if (!cal.isNull() && !cal["start"].isNull()) {
    o.cal = true;
    copyStr(o.calTitle, sizeof(o.calTitle), cal["title"]);
    o.calStart = cal["start"].as<uint32_t>();
    o.calEnd = cal["end"] | 0UL;
    if (o.calEnd <= o.calStart) o.calEnd = o.calStart + 1;  // keeps the progress maths sane
  }
  o.slack = slack.isNull() ? 0 : (int16_t)(slack["n"] | 0);
}

// ------------------------------------------------------------------ cmd (USB only)
// Pairing / Wi-Fi setup (TRANSPORTS.md §3). Physical access to the cable is
// the authorization, so these never run over a radio.
static Result handleCmd(JsonDocument &doc, AppState &st, LinkCtx &ctx) {
  const char *cmd = doc["cmd"] | "";
  JsonDocument r;
  r["t"] = "cmd";
  r["cmd"] = cmd;
  const char *err = "unknown cmd";
  bool add = !strcmp(cmd, "wifi_add"), forget = !strcmp(cmd, "wifi_forget");
  bool pair = !strcmp(cmd, "pair"), unpair = !strcmp(cmd, "unpair"), radioCmd = !strcmp(cmd, "radio");
  if (add || forget) {
#if WM_WIFI
    err = nullptr;
    if (add) err = wifilink::addNetwork(doc["ssid"] | "", doc["psk"] | "", doc["token"] | "", st);
    else wifilink::forget(st);
#else
    err = "no wifi in this build";
#endif
  } else if (pair || unpair) {  // the key alone: BLE-only builds, or re-keying
#if WM_WIFI || WM_BLE
    err = nullptr;
    if (pair) err = pairkey::set(doc["token"] | "");
    else pairkey::clear();
#else
    err = "no radio in this build";
#endif
  } else if (radioCmd) {  // saved; main.cpp restarts once this reply is out
#if WM_WIFI || WM_BLE
    err = radio::request(doc["mode"] | "");
#else
    err = "no radio in this build";
#endif
  }
  r["ok"] = err == nullptr;
  if (err) r["err"] = err;
  emit(r, ctx.out);
  return Result::Cmd;
}

// ------------------------------------------------------------------ input
template <typename T>
static bool replaceIfChanged(T &cur, const T &next) {
  if (memcmp(&cur, &next, sizeof(T)) == 0) return false;
  memcpy(&cur, &next, sizeof(T));
  return true;
}

Result handleLine(char *line, size_t len, AppState &st, LinkCtx &ctx, uint16_t &dirty) {
  dirty = 0;
  if (len == 0 || line[0] != '{') return Result::Ignored;

  JsonDocument doc;
  DeserializationError e = deserializeJson(doc, line, len);
  if (e) {
    st.link.parseErrors++;
    sendErr(ctx.out, "json", e.c_str(), -1);
    return Result::Error;
  }

  const char *t = doc["t"] | "";
  if (strcmp(t, "ping") == 0) {
    sendHello(st, ctx);
    return Result::Ping;
  }
  if (strcmp(t, "auth") == 0) {
#if WM_WIFI || WM_BLE
    if (ctx.wireless()) {
      if (pairkey::check(ctx.nonce, doc["mac"] | "")) {
        ctx.authed = true;
        return Result::Auth;
      }
      sendErr(ctx.out, "auth", "bad pairing key", -1);
      return Result::AuthFail;
    }
#endif
    return Result::Ignored;
  }
  if (strcmp(t, "cmd") == 0) {
    if (ctx.wireless()) {
      sendErr(ctx.out, "cmd", "usb only", -1);
      return Result::Error;
    }
    return handleCmd(doc, st, ctx);
  }
  if (strcmp(t, "state") != 0) return Result::Ignored;  // unknown types are fine

  long seq = doc["seq"] | -1L;
  if (!ctx.authed) {
    sendErr(ctx.out, "auth", "not authenticated", seq);
    return Result::AuthFail;
  }
  if ((doc["v"] | 0) != WM_PROTO) {
    sendErr(ctx.out, "proto", "unsupported protocol version", seq);
    return Result::Error;
  }

  st.link.lastSeq = seq < 0 ? 0 : (uint32_t)seq;
  st.link.snapshots++;
  st.link.lastStateMs = millis();

  uint32_t now = doc["now"] | 0UL;
  if (now > 1700000000UL) {
    st.clock.valid = true;
    st.clock.epoch = now;
    st.clock.tz = doc["tz"] | 0L;
    st.clock.atMs = st.link.lastStateMs;
  }

  // Parse into zeroed scratch copies (static: ~1.4 KB, kept off the loop stack)
  // so memcmp sees deterministic padding, then swap in only what changed.
  static HeaderState nh;
  static ClaudeState nc;
  static PrState np;
  memset(&nh, 0, sizeof(nh));
  memset(&nc, 0, sizeof(nc));
  memset(&np, 0, sizeof(np));
  parseHeader(doc["cal"], doc["slack"], nh);
  parseClaude(doc["claude"], nc);
  parsePrs(doc["prs"], np);

  if (replaceIfChanged(st.hdr, nh))                  dirty |= Z_HEADER;
  if (replaceIfChanged(st.claude.focus, nc.focus))   dirty |= Z_CLAUDE;
  if (replaceIfChanged(st.claude.chips, nc.chips))   dirty |= Z_SESSIONS;
  if (replaceIfChanged(st.claude.limits, nc.limits)) dirty |= Z_LIMITS;
  bool prWasPresent = st.prs.head.present;
  if (replaceIfChanged(st.prs.head, np.head)) {      // `at` moves every poll: header only
    dirty |= Z_PRHEAD;
    if (prWasPresent != np.head.present) dirty |= Z_PRCOUNT | Z_PRLIST;
  }
  if (replaceIfChanged(st.prs.counts, np.counts))    dirty |= Z_PRCOUNT;
  if (replaceIfChanged(st.prs.rows, np.rows))        dirty |= Z_PRLIST;
  return Result::State;
}

}  // namespace proto
