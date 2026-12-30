// Non-blocking line assembler over UART0 (USB, CH340C). One JSON per line.
#pragma once
#include <stddef.h>
#include "model.h"

namespace seriallink {

void begin();

// Drop everything received so far, including a half-assembled line.
void flush();

// Returns true when a complete line is ready; `line` is NUL-terminated and
// valid until the next call. Over-long lines are dropped (err "too_long").
bool poll(char *&line, size_t &len, AppState &st);

}  // namespace seriallink
