# CLAUDE.md

Guidance for working in this repo. Docs, code and code comments are in English.
Machine-specific notes go to `CLAUDE.local.md` (not in git).

## What this is

An ESP32 desk display showing Claude
Code status (traffic light, current tool, parallel sessions, 5h/7d limits) and
PR counters. **No Home Assistant** — a Python agent on the laptop pushes JSON
snapshots over USB serial (the same cable powers the board), over Wi-Fi/TCP
(`e32r32p-wifi`) or Bluetooth LE (`e32r32p-ble`); the default `e32r32p-wifi-ble`
has both and runs one per boot (`scripts/radio.sh wifi|ble`); the
protocol is the same on every link.

Read before changing anything substantial:
- `docs/SPEC.md` — requirements (FR-*/NFR-* ids), phases, open questions Q1–Q11
- `docs/ARCHITECTURE.md` — design + decisions D1–D17
- `docs/PROTOCOL.md` — wire format; `host/fixtures/*.json` are its examples
- `docs/UI.md` — zones/coordinates; `docs/HARDWARE.md` — pins and gotchas
- `docs/TRANSPORTS.md` — USB / Wi-Fi / BLE, pairing, firmware variants

## Principles (don't erode these)

- **Fat agent, thin device.** Aggregation, focus choice, string formatting and
  truncation live in Python. Firmware parses, renders, and keeps time.
- **Full snapshots, never deltas.** Every message is self-sufficient.
- **Hooks are cheap and dumb:** stdlib only, no network, always exit 0.
- **Never clobber the user's Claude Code config**: the statusline is a tee
  around the existing one; hooks are merged.

## Board facts (LCDwiki E32R32P — fixed)

- ESP32-D0WD-V3, no PSRAM, 4 MB flash, CH340C USB-UART (not native USB).
- ST7789P3 240×320 IPS on HSPI pins: SCK 14, MOSI 13, MISO 12, CS 15, DC 2,
  RST = EN (no GPIO), BL 27. Touch XPT2046 shares the bus (CS 33, IRQ 36).
- RGB LED 22/16/17 is common-anode (LOW = on). Amp enable IO4 is active-LOW —
  `boardInit()` drives it HIGH first. BOOT button IO0.
- `LINE_MAX` is a libc macro — that's why the buffer constant is `LINE_BUF_MAX`.

## Build / flash / observe

```bash
PIO=~/.platformio/penv/bin/pio
$PIO run -d firmware -e e32r32p                # build
scripts/flash.sh [usb|wifi|ble|all|<env>]     # upload; default env e32r32p-wifi-ble (stops/starts the agent)
scripts/radio.sh [wifi|ble]                    # two-radio build: which radio runs (over USB, board restarts)
scripts/wifi.sh here | add "SSID" | status | forget   # Wi-Fi pairing over USB (stops/starts the agent)
scripts/ble.sh status | pair | log             # BLE bridge state; key-only pairing over USB
scripts/agent.sh status|stop|start|restart     # the installed LaunchAgent
host/install.sh                                # redeploy host code after changes (idempotent)
```

PlatformIO is expected in `~/.platformio/penv`. The agent holds the port: use
`scripts/flash.sh` (not a bare `pio -t upload`) and stop it before ad-hoc
`wm_agent send` sessions. Opening the port reboots the board (HARDWARE §3.6).
The calendar helper (`host/calendar`, Swift/EventKit, own LaunchAgent) holds a
TCC calendar grant tied to its code hash: changing `wm_calendar.swift` or
`Info.plist` means a new macOS permission prompt for the owner — keep it dumb
and put meeting logic in `collectors/calendar.py`. `host/calendar/install.sh`
is safe to rerun (keeps the bundle if the signed binary is identical).
The BLE bridge (`host/ble`, Swift/CoreBluetooth, own LaunchAgent, Unix socket
`<state>/ble.sock`) works the same way: its Bluetooth grant is tied to the code
hash, so keep `wm_ble.swift` a dumb byte pipe and put link logic in the agent.
When only `wm_agent` changed, redeploying = copy `host/wm_agent` over
`~/.local/share/work-monitor/wm_agent` + `scripts/agent.sh restart` (no
settings.json involved); `host/install.sh` touches settings.json, so in auto
mode the owner runs it (`! <abs path>/host/install.sh`).
Agent loop is event-driven (select on the port + cheap stat() of state dirs);
keep it that way — no fixed-interval polling, it runs on a laptop battery.

`pio device monitor` needs a TTY and fails in this harness. Talk to the board
with the agent CLI instead (it prints device log lines too):

```bash
cd host && ~/.platformio/penv/bin/python -m wm_agent ports
cd host && ~/.platformio/penv/bin/python -m wm_agent send fixtures/state_waiting.json --wait 5
```

(`~/.platformio/penv/bin/python` is 3.11 with pyserial — handy when no venv exists.)

Host tests (hooks run as subprocesses; the agent loop runs against a fake
device on a pty, so no hardware is needed):

```bash
cd host && ~/.platformio/penv/bin/python -m unittest discover -s tests
```

Never run `host/install.sh` or `claude-install` against the real
`~/.claude/settings.json` without the owner's go-ahead — test merges on a copy
(`claude-install --settings <copy> --chain <tmp>`).

## Conventions

- Firmware: small modules under `firmware/src/` (board, config, model,
  link_serial, link_wifi, link_ble, pairkey, radio, power, protocol, ui, fonts); globals stay file-static;
  fixed-size strings in the model (no heap churn, no PSRAM). Firmware variants
  are PlatformIO envs gated by `WM_WIFI` / `WM_BLE`; replies go back over
  the link the line came from (`LinkCtx`); `cmd` (pairing) is USB-only.
- Rendering: each zone is drawn into ONE shared `Arduino_Canvas` (240×114,
  ~55 KB) and blitted with `draw16bitRGBBitmap` — never draw zones straight to
  the panel (flicker), never allocate a full-screen framebuffer (no PSRAM).
- Model sub-structs map 1:1 to zones; protocol.cpp memsets scratch copies and
  memcmp's them to compute dirty zones — keep new fields inside the right struct.
- Fonts: u8g2 data via `fonts.cpp` only (keeps U8g2 headers away from
  Arduino_GFX). The `…` glyph is missing — protocol.cpp swaps it for `...`.
- Host: Python ≥ 3.11, stdlib + pyserial only.
- Comments explain *why*, terse.
- When a requirement changes, update `docs/SPEC.md` (and the relevant doc) in
  the same change; keep fixtures in sync with `docs/PROTOCOL.md`.
- Verify on the real board (build → flash → send fixtures → read replies)
  before calling firmware work done. There is no CI.
