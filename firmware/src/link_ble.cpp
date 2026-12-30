#include "config.h"
#if WM_BLE
#include "link_ble.h"
#include <Arduino.h>
#include <NimBLEDevice.h>
#include <freertos/stream_buffer.h>
#include "pairkey.h"

namespace blelink {

static const uint16_t NONE = BLE_HS_CONN_HANDLE_NONE;

// NimBLE callbacks run in its host task: they only queue bytes and raise
// flags; loop() does everything else (same split as link_wifi's events).
static StreamBufferHandle_t rxq = nullptr;  // heap, not .bss: a Wi-Fi boot never pays for it
static volatile bool evConn = false, evDown = false, evSub = false, evUnsub = false, rxLost = false;
static volatile uint16_t evHandle = NONE, peerMtu = 23;

static NimBLEServer *srv = nullptr;
static NimBLECharacteristic *tx = nullptr;
static uint16_t conn = NONE;  // loop()'s view of the central (set once it subscribes)
static uint16_t linked = NONE;  // connected at the link layer, maybe not subscribed yet
static uint32_t linkedMs = 0, advCheckMs = 0, advFastUntil = 0;
static bool advFast = false;

// (Re)start advertising: fast first, slow later (config.h, BLE_ADV_*).
static bool advertise(bool fast) {
  NimBLEAdvertising *adv = NimBLEDevice::getAdvertising();
  if (adv->isAdvertising()) adv->stop();
  uint16_t iv = fast ? BLE_ADV_FAST : BLE_ADV_SLOW;
  adv->setMinInterval(iv);
  adv->setMaxInterval(iv);
  advFast = fast;
  advFastUntil = millis() + BLE_ADV_FAST_MS;
  return adv->start();
}
static LinkCtx cctx;
static char buf[LINE_BUF_MAX];
static size_t n = 0;
static const char *bad = nullptr;  // why the line being assembled will be dropped
static uint8_t chunk[128];         // bytes taken from rxq, not yet consumed
static size_t cLen = 0, cPos = 0;
static uint32_t lastRxMs = 0;

// A notification carries at most MTU-3 bytes, so one protocol line goes out
// as several. notify() fails while the controller is out of buffers: wait.
class Notifier : public Print {
 public:
  size_t write(uint8_t c) override { return write(&c, 1); }
  size_t write(const uint8_t *p, size_t len) override {
    if (conn == NONE) return 0;  // NONE would mean "every subscriber"
    size_t max = peerMtu > 23 ? peerMtu - 3 : 20;
    for (size_t off = 0; off < len;) {
      size_t k = len - off < max ? len - off : max;
      for (int tries = 0; !tx->notify(p + off, k, conn); tries++) {
        if (conn == NONE || tries >= BLE_NOTIFY_TRIES) return off;
        delay(5);
      }
      off += k;
    }
    return len;
  }
};
static Notifier out;

class ServerCb : public NimBLEServerCallbacks {
  void onConnect(NimBLEServer *, NimBLEConnInfo &ci) override {
    evHandle = ci.getConnHandle();
    peerMtu = ci.getMTU();
    evConn = true;
  }
  void onDisconnect(NimBLEServer *, NimBLEConnInfo &, int) override { evDown = true; }
  void onMTUChange(uint16_t mtu, NimBLEConnInfo &) override { peerMtu = mtu; }
};

class RxCb : public NimBLECharacteristicCallbacks {
  void onWrite(NimBLECharacteristic *c, NimBLEConnInfo &) override {
    const NimBLEAttValue &v = c->getValue();
    if (xStreamBufferSend(rxq, v.data(), v.size(), 0) != v.size()) rxLost = true;
  }
};

class TxCb : public NimBLECharacteristicCallbacks {
  // The central listens now: that's when it gets its hello (cf. a new TCP client).
  void onSubscribe(NimBLECharacteristic *, NimBLEConnInfo &ci, uint16_t sub) override {
    if (sub & 1) {
      evHandle = ci.getConnHandle();
      evSub = true;
    } else {
      evUnsub = true;  // nobody listens any more: free the board for the next one
    }
  }
};

static ServerCb serverCb;
static RxCb rxCb;
static TxCb txCb;

static void resetRx() {
  n = 0;
  bad = nullptr;
  cLen = cPos = 0;
  xStreamBufferReset(rxq);
  rxLost = false;
}

void begin(AppState &st) {
  rxq = xStreamBufferCreate(BLE_RX_BUF, 1);
  if (!rxq) {
    Serial.println("ble: no memory for the receive buffer");
    return;
  }
  if (!NimBLEDevice::init(pairkey::name())) {
    Serial.println("ble: NimBLE init failed");
    return;
  }
  NimBLEDevice::setMTU(BLE_MTU);
  srv = NimBLEDevice::createServer();
  srv->setCallbacks(&serverCb, false);
  // Advertising stops on connect (one central at a time). Restarted from
  // poll(), not by NimBLE's advertiseOnDisconnect(): its restart sometimes
  // never happened, and when it did the Mac often couldn't find the board
  // for 6+ s (measured; a restart from loop() was found in 0.2-0.6 s).
  srv->advertiseOnDisconnect(false);
  NimBLEService *svc = srv->createService(BLE_SVC_UUID);
  NimBLECharacteristic *rx =
      svc->createCharacteristic(BLE_RX_UUID, NIMBLE_PROPERTY::WRITE | NIMBLE_PROPERTY::WRITE_NR, BLE_MTU);
  rx->setCallbacks(&rxCb);
  tx = svc->createCharacteristic(BLE_TX_UUID, NIMBLE_PROPERTY::NOTIFY);
  tx->setCallbacks(&txCb);

  // 128-bit UUID + name don't fit one 31-byte packet: the name goes in the scan response.
  NimBLEAdvertising *adv = NimBLEDevice::getAdvertising();
  NimBLEAdvertisementData ad, sr;
  ad.setFlags(BLE_HS_ADV_F_DISC_GEN | BLE_HS_ADV_F_BREDR_UNSUP);
  ad.addServiceUUID(BLE_SVC_UUID);
  sr.setName(pairkey::name());
  adv->enableScanResponse(true);
  adv->setAdvertisementData(ad);
  adv->setScanResponseData(sr);
  bool ok = advertise(true);
  st.ble.built = true;
  Serial.printf("ble: %s as %s, addr %s\n", ok ? "advertising" : "advertising FAILED", pairkey::name(),
                NimBLEDevice::getAddress().toString().c_str());
}

void drop() {
  if (conn != NONE && srv) srv->disconnect(conn);
}

void stop() {
  if (!srv) return;  // never started (a Wi-Fi boot)
  drop();
  NimBLEDevice::getAdvertising()->stop();
  delay(50);  // let the disconnect out before the radio goes
}

bool poll(char *&line, size_t &len, AppState &st, LinkCtx *&ctx) {
  if (!srv) return false;  // a Wi-Fi boot
  uint32_t now = millis();
  if (evDown) {  // before evConn/evSub: a quick reconnect raises all three
    evDown = false;
    Serial.printf("ble: central gone, heap %lu/min %lu\n", (unsigned long)ESP.getFreeHeap(),
                  (unsigned long)ESP.getMinFreeHeap());
    conn = linked = NONE;
    st.ble.conn = false;
    advCheckMs = 0;  // advertise again right away (below)
    cctx.authed = false;
    resetRx();
  }
  if (evConn) {
    evConn = false;
    linked = evHandle;
    linkedMs = now;
    st.ble.conn = true;
    lastRxMs = now;
    Serial.printf("ble: central connected (handle %u)\n", (unsigned)linked);
  }
  if (evSub) {
    evSub = false;
    conn = evHandle;
    st.ble.conn = true;
    cctx.out = &out;
    cctx.kind = LinkKind::Ble;
    cctx.authed = false;
    pairkey::newNonce(cctx.nonce, sizeof(cctx.nonce));
    resetRx();
    lastRxMs = now;
    Serial.printf("ble: central subscribed, mtu %u, heap %lu/min %lu\n", (unsigned)peerMtu,
                  (unsigned long)ESP.getFreeHeap(), (unsigned long)ESP.getMinFreeHeap());
    proto::sendHello(st, cctx);
  }
  // A link nobody subscribed on (a central that gave up halfway, a stale
  // system-level connection on the Mac) would keep the board from
  // advertising forever: one connection at a time, and the idle timeout
  // below only runs for a subscribed central.
  if (evUnsub) {
    evUnsub = false;
    if (conn != NONE) {
      Serial.println("ble: central unsubscribed: dropping it");
      drop();
    }
  }
  if (conn == NONE && linked != NONE && now - linkedMs > BLE_SUB_WAIT_MS) {
    Serial.printf("ble: central %u never subscribed: dropping it\n", (unsigned)linked);
    srv->disconnect(linked);
    linked = NONE;
  }
  // Nobody linked: make sure we advertise (after a disconnect, and as a
  // watchdog: a start can fail while the controller still tears the link down).
  if (linked == NONE && (advCheckMs == 0 || now - advCheckMs > BLE_ADV_CHECK_MS)) {
    advCheckMs = now ? now : 1;
    if (!NimBLEDevice::getAdvertising()->isAdvertising()) {
      if (!advertise(true)) Serial.println("ble: advertising restart failed, retrying");
    } else if (advFast && (int32_t)(now - advFastUntil) >= 0) {
      advertise(false);  // nobody came in 30 s: slow down
    }
  }
  if (conn == NONE) return false;
  if (now - lastRxMs > BLE_CLIENT_IDLE_MS) {  // laptop slept / helper gone: free the board
    drop();
    return false;
  }
  if (rxLost) {  // bytes didn't fit: the line in progress is broken
    rxLost = false;
    bad = "overrun";
  }
  for (;;) {
    if (cPos == cLen) {
      cLen = xStreamBufferReceive(rxq, chunk, sizeof(chunk), 0);
      cPos = 0;
      if (cLen == 0) return false;
      lastRxMs = now;
    }
    while (cPos < cLen) {
      char c = (char)chunk[cPos++];
      if (c == '\n') {
        if (bad) {
          if (bad[0] == 't') st.link.tooLong++;
          proto::sendErr(&out, bad, bad[0] == 't' ? "line exceeds LINE_BUF_MAX" : "BLE receive overrun", -1);
          n = 0;
          bad = nullptr;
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
      if (bad) continue;
      if (n < LINE_BUF_MAX - 1) buf[n++] = c;
      else bad = "too_long";
    }
  }
}

}  // namespace blelink
#endif  // WM_BLE
