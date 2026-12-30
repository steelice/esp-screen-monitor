#include "config.h"
#if WM_WIFI
#include "link_wifi.h"
#include <Arduino.h>
#include <ESPmDNS.h>
#include <Preferences.h>
#include <WiFi.h>
#include <string.h>
#include "pairkey.h"

namespace wifilink {

struct Net {
  char ssid[33];
  char psk[65];
};
static Net nets[WIFI_MAX_NETS];
static uint8_t nNets = 0;
static const char *host = "";  // pairkey::name()

static bool enabled = false;  // this boot's radio is Wi-Fi (radio.h)
static bool radioOn = false, mdnsUp = false, serverUp = false;
static int cur = 0;                      // saved network being tried / used
static uint8_t lastGood = 0;             // NVS "last": the network that came up last time
static int pendingNet = -1;              // switchNet(): join this one at pendingAt
static uint8_t switchTries = 0;          // joins the driver refused in a row (see tryNet)
static uint32_t tryStartMs = 0, rssiMs = 0, pendingAt = 0;
static volatile bool evUp = false, evDown = false;  // set in the Wi-Fi task, handled in loop()

static WiFiServer server(WIFI_PORT);
static WiFiClient client;
static LinkCtx cctx;
static char buf[LINE_BUF_MAX];
static size_t n = 0;
static bool overflow = false;
static uint32_t lastRxMs = 0;

// ------------------------------------------------------------------ NVS
static void load() {
  Preferences p;
  p.begin("wmnet", false);  // read-write creates the namespace: no NOT_FOUND log on a fresh board
  nNets = p.getUChar("n", 0);
  if (nNets > WIFI_MAX_NETS) nNets = WIFI_MAX_NETS;
  char k[4];
  for (uint8_t i = 0; i < nNets; i++) {
    snprintf(k, sizeof(k), "s%u", i);
    p.getString(k, nets[i].ssid, sizeof(nets[i].ssid));
    snprintf(k, sizeof(k), "p%u", i);
    p.getString(k, nets[i].psk, sizeof(nets[i].psk));
  }
  lastGood = p.getUChar("last", 0);
  p.end();
}

// Boot starts with the network that worked last: after `wifi here` at a new
// place the board is back on it in seconds, not after a rotation lap.
static void saveLast(uint8_t i) {
  if (i == lastGood) return;  // spare the flash
  lastGood = i;
  Preferences p;
  p.begin("wmnet", false);
  p.putUChar("last", i);
  p.end();
}

// Key by key, no clear(): the pairing key (pairkey.cpp) shares the namespace.
static void save() {
  Preferences p;
  p.begin("wmnet", false);
  p.putUChar("n", nNets);
  char k[4];
  for (uint8_t i = 0; i < WIFI_MAX_NETS; i++) {
    snprintf(k, sizeof(k), "s%u", i);
    if (i < nNets) p.putString(k, nets[i].ssid);
    else if (p.isKey(k)) p.remove(k);
    snprintf(k, sizeof(k), "p%u", i);
    if (i < nNets) p.putString(k, nets[i].psk);
    else if (p.isKey(k)) p.remove(k);
  }
  p.end();
}

// ------------------------------------------------------------------ radio
static void onEvent(arduino_event_id_t e, arduino_event_info_t) {
  if (e == ARDUINO_EVENT_WIFI_STA_GOT_IP) evUp = true;
  else if (e == ARDUINO_EVENT_WIFI_STA_DISCONNECTED || e == ARDUINO_EVENT_WIFI_STA_LOST_IP) evDown = true;
}

static void armSwitch(int i) {
  WiFi.disconnect(false, false);
  pendingNet = i;
  pendingAt = millis() + WIFI_SWITCH_MS;
  tryStartMs = millis();
}

static void tryNet(int i) {
  cur = i;
  tryStartMs = millis();
  // Refused while the core still runs an attempt of its own: right after boot
  // it retries a failed first join once, whatever we asked for meanwhile.
  // Abort that one too and ask again instead of waiting a rotation lap.
  if (WiFi.begin(nets[i].ssid, nets[i].psk) == WL_CONNECT_FAILED && ++switchTries <= WIFI_SWITCH_RETRIES)
    armSwitch(i);
}

// The driver refuses a new config while an attempt is running ("sta is
// connecting, cannot set config"), and the core's auto-reconnect keeps one
// running for a missing network forever. So: abort it (reason ASSOC_LEAVE,
// which auto-reconnect leaves alone), then join from poll() a bit later.
static void switchNet(int i) {
  switchTries = 0;
  armSwitch(i);
}

static void radioStart() {
  static bool evRegistered = false;  // forget() + add again must not register twice
  if (!evRegistered) {
    WiFi.onEvent(onEvent);
    evRegistered = true;
  }
  if (!radioOn) {
    WiFi.setHostname(host);
    WiFi.mode(WIFI_STA);
    WiFi.setSleep(true);  // modem sleep: +0.1-0.3 s latency, far less current
    WiFi.setAutoReconnect(true);
    radioOn = true;
  }
  switchTries = 0;
  tryNet(lastGood < nNets ? lastGood : 0);
}

static void onUp(AppState &st) {
  NetState &ns = st.net;
  ns.up = true;
  if (!ns.ipMs) ns.ipMs = millis();
  strlcpy(ns.ssid, WiFi.SSID().c_str(), sizeof(ns.ssid));
  strlcpy(ns.ip, WiFi.localIP().toString().c_str(), sizeof(ns.ip));
  ns.rssi = (int8_t)WiFi.RSSI();
  saveLast((uint8_t)cur);
  if (!mdnsUp && MDNS.begin(host)) {
    mdnsUp = true;
    MDNS.addService("wmon", "tcp", WIFI_PORT);
    MDNS.addServiceTxt("wmon", "tcp", "proto", String(WM_PROTO));
  }
  if (!serverUp) {
    server.begin();
    server.setNoDelay(true);
    serverUp = true;
  }
  Serial.printf("wifi: %s ip %s rssi %d host %s.local heap %lu/min %lu\n", ns.ssid, ns.ip, ns.rssi, host,
                (unsigned long)ESP.getFreeHeap(), (unsigned long)ESP.getMinFreeHeap());
  proto::sendNet(&Serial, ns);  // an agent on USB learns where to find us
}

static void radioStop(bool erase) {
  if (mdnsUp) MDNS.end();
  if (serverUp) server.end();
  mdnsUp = serverUp = false;
  pendingNet = -1;
  if (radioOn) {
    WiFi.disconnect(true, erase);
    WiFi.mode(WIFI_OFF);
    radioOn = false;
  }
}

// ------------------------------------------------------------------ public
void begin(AppState &st, bool run) {
  enabled = run;
  host = pairkey::name();
  load();
  st.net.built = true;
  st.net.nets = nNets;
  strlcpy(st.net.host, host, sizeof(st.net.host));
  if (nNets && enabled) radioStart();
}

void drop() {
  if (client) client.stop();
  n = 0;
  overflow = false;
}

void stop() {
  drop();
  delay(50);  // let the FIN out before the radio goes: the agent sees the drop at once
  radioStop(false);
}

bool poll(char *&line, size_t &len, AppState &st, LinkCtx *&ctx) {
  if (!radioOn) return false;
  uint32_t now = millis();
  if (evUp) {
    evUp = false;
    onUp(st);
  }
  if (evDown) {
    evDown = false;
    if (st.net.up) tryStartMs = now;  // rotation timer starts at the loss
    st.net.up = false;
  }
  if (pendingNet >= 0 && (int32_t)(now - pendingAt) >= 0) {
    int i = pendingNet;
    pendingNet = -1;
    tryNet(i);
  }
  // Several saved networks: the current one didn't come up in time -> next.
  // With one, the driver's auto-reconnect keeps trying on its own.
  if (!st.net.up && nNets > 1 && pendingNet < 0 && now - tryStartMs > WIFI_TRY_MS) switchNet((cur + 1) % nNets);
  if (st.net.up && now - rssiMs > WIFI_RSSI_MS) {
    rssiMs = now;
    st.net.rssi = (int8_t)WiFi.RSSI();
  }
  if (!serverUp) return false;

  WiFiClient nc = server.accept();
  if (nc) {  // a new agent connection replaces the old one (it reconnected)
    drop();
    client = nc;
    client.setNoDelay(true);
    lastRxMs = now;
    cctx.out = &client;
    cctx.kind = LinkKind::Wifi;
    cctx.authed = false;
    pairkey::newNonce(cctx.nonce, sizeof(cctx.nonce));
    proto::sendHello(st, cctx);
  }
  if (!client) return false;
  if (!client.connected() && client.available() == 0) {
    drop();
    return false;
  }
  if (now - lastRxMs > WIFI_CLIENT_IDLE_MS) {  // half-open (laptop slept): free the slot
    drop();
    return false;
  }
  while (client.available() > 0) {
    char c = (char)client.read();
    lastRxMs = now;
    if (c == '\n') {
      if (overflow) {
        st.link.tooLong++;
        proto::sendErr(&client, "too_long", "line exceeds LINE_BUF_MAX", -1);
        n = 0;
        overflow = false;
        continue;
      }
      if (n > 0 && buf[n - 1] == '\r') n--;
      buf[n] = '\0';
      line = buf;
      len = n;
      n = 0;
      st.link.lines++;
      ctx = &cctx;
      return true;
    }
    if (overflow) continue;
    if (n < LINE_BUF_MAX - 1) buf[n++] = c;
    else overflow = true;
  }
  return false;
}

const char *addNetwork(const char *ssid, const char *psk, const char *tok, AppState &st) {
  size_t ls = strlen(ssid), lp = strlen(psk);
  if (ls < 1 || ls > 32) return "bad ssid";
  if (lp != 0 && (lp < 8 || lp > 63)) return "bad psk";
  if (const char *e = pairkey::set(tok)) return e;
  int i = 0;
  while (i < nNets && strcmp(nets[i].ssid, ssid) != 0) i++;
  if (i == nNets) {
    if (nNets == WIFI_MAX_NETS) {  // full: drop the oldest
      memmove(&nets[0], &nets[1], sizeof(Net) * (WIFI_MAX_NETS - 1));
      i = WIFI_MAX_NETS - 1;
    } else {
      nNets++;
    }
  }
  strlcpy(nets[i].ssid, ssid, sizeof(nets[i].ssid));
  strlcpy(nets[i].psk, psk, sizeof(nets[i].psk));
  save();
  saveLast((uint8_t)i);  // the next boot starts with it, even before it ever came up
  st.net.nets = nNets;
  if (!enabled) return nullptr;
  if (!radioOn) radioStart();
  st.net.up = false;
  switchNet(i);  // join the new network right away (after the reply has gone out)
  return nullptr;
}

void forget(AppState &st) {
  drop();
  nNets = 0;
  save();
  saveLast(0);
  pairkey::clear();
  radioStop(true);
  bool built = st.net.built;
  memset(&st.net, 0, sizeof(st.net));
  st.net.built = built;
  strlcpy(st.net.host, host, sizeof(st.net.host));
}

}  // namespace wifilink
#endif  // WM_WIFI
