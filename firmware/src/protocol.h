// Wire protocol v1 — docs/PROTOCOL.md. Host -> device: ping, state, auth, cmd.
// Device -> host: hello, ack, err, cmd (reply), net. Lines not starting with
// '{' are logs. The same lines run over USB, Wi-Fi and BLE (TRANSPORTS.md).
#pragma once
#include <Print.h>
#include <stddef.h>
#include <stdint.h>
#include "model.h"

// Per-link context: where replies go and whether the link may send snapshots.
struct LinkCtx {
  Print *out;
  LinkKind kind;
  bool authed;        // USB is trusted from the start; radios need a good `auth`
  char nonce[17];     // radio: the challenge sent in this connection's hello
  bool wireless() const { return kind != LinkKind::Usb; }
};

namespace proto {

enum class Result { Ignored, Ping, State, Error, Auth, AuthFail, Cmd };

// Parses one line and updates `st`. On State, `dirty` gets the zones whose
// data changed; the caller renders them, then acks. AuthFail: drop the link.
Result handleLine(char *line, size_t len, AppState &st, LinkCtx &ctx, uint16_t &dirty);

void sendHello(const AppState &st, const LinkCtx &ctx);
void sendAck(const LinkCtx &ctx, uint32_t seq, uint32_t ms);
void sendErr(Print *out, const char *code, const char *msg, long seq);
void sendNet(Print *out, const NetState &n);  // Wi-Fi came up: tells a USB agent the address
const char *resetReason();                    // "poweron", "brownout", "panic", ...

}  // namespace proto
