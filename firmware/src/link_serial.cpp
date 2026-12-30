#include "link_serial.h"
#include <Arduino.h>
#include "config.h"
#include "protocol.h"

namespace seriallink {

static char buf[LINE_BUF_MAX];
static size_t n = 0;
static bool overflow = false;

void begin() {
  // Must precede begin(): the default 256-byte RX FIFO drops most of a snapshot.
  Serial.setRxBufferSize(SERIAL_RX_BUF);
  Serial.begin(SERIAL_BAUD);
}

void flush() {
  while (Serial.available() > 0) Serial.read();
  n = 0;
  overflow = false;
}

bool poll(char *&line, size_t &len, AppState &st) {
  while (Serial.available() > 0) {
    char c = (char)Serial.read();
    if (c == '\n') {
      if (overflow) {
        st.link.tooLong++;
        proto::sendErr(&Serial, "too_long", "line exceeds LINE_BUF_MAX", -1);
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
      return true;  // one line per call; the rest stays in the UART buffer
    }
    if (overflow) continue;
    if (n < LINE_BUF_MAX - 1) buf[n++] = c;
    else overflow = true;
  }
  return false;
}

}  // namespace seriallink
